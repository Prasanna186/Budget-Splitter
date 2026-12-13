(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const state = {
    base: sessionStorage.getItem("budget_splitter_url") || location.origin,
    token: sessionStorage.getItem("budget_splitter_token") || "",
    trips: [], trip: null, expenses: [], balances: null, budget: null, settlements: [],
    tab: "overview", editing: null, toastTimer: null,
  };
  const categories = ["food", "accommodation", "transport", "activities", "groceries", "shopping", "other"];
  const categoryNames = { food: "Food & dining", accommodation: "Accommodation", transport: "Transport", activities: "Activities", groceries: "Groceries", shopping: "Shopping", other: "Other" };
  const icons = ["✈", "☼", "⌂", "↗", "◒", "♧"];

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  }
  function amountValue(money) {
    const match = String(money ?? "").match(/(-?\d[\d,]*(?:\.\d{1,2})?)/);
    return match ? Number(match[1].replaceAll(",", "")) : 0;
  }
  function formatDate(value) {
    if (!value) return "";
    return new Date(`${value}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  function showToast(message, error = false) {
    const toast = $("#toast");
    toast.textContent = message;
    toast.style.background = error ? "#874b43" : "#203c2b";
    toast.classList.add("show");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove("show"), 3000);
  }
  async function api(path, options = {}) {
    const response = await fetch(`${state.base.replace(/\/$/, "")}${path}`, {
      ...options,
      headers: { ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}), ...(options.headers || {}) },
    });
    const type = response.headers.get("content-type") || "";
    const payload = type.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      if (response.status === 401) showConnection(true);
      throw new Error(payload?.error || payload?.detail || `Request failed (${response.status})`);
    }
    return payload;
  }
  function showConnection(clearError = false) {
    if (clearError) $("#connection-error").textContent = "The server rejected that token. Check the URL and token, then reconnect.";
    $("#server-url").value = state.base === "null" ? "" : state.base;
    $("#server-token").value = state.token;
    $("#connection-dialog").showModal();
  }
  function setConnection(online) {
    $("#connection-label").textContent = online ? "Connected to your server" : "Not connected";
    $(".status-dot").classList.toggle("online", online);
  }
  function renderDashboard() {
    $("#metric-trips").textContent = state.trips.length;
    const totalExpenses = state.trips.reduce((count, trip) => count + (trip.expense_count || 0), 0);
    $("#metric-spend").textContent = totalExpenses;
    $("#metric-settle").textContent = state.dashboardSettlementCount ?? "—";
    $("#trip-grid").innerHTML = state.trips.map((trip, index) => {
      const spend = state.tripSummaries?.[trip.trip_id]?.total?.spent || "—";
      const people = trip.participants || [];
      return `<article class="trip-card" data-trip="${escapeHtml(trip.trip_id)}" tabindex="0" role="button" aria-label="Open ${escapeHtml(trip.name)}">
        <div class="trip-card-top"><div class="trip-emoji">${icons[index % icons.length]}</div><span class="trip-card-arrow">↗</span></div>
        <h3>${escapeHtml(trip.name)}</h3><div class="trip-card-meta">${people.length} ${people.length === 1 ? "person" : "people"} <span>·</span> ${escapeHtml(trip.currency)}</div>
        <div class="trip-card-bottom"><div><span class="trip-card-spend">${escapeHtml(spend)}</span><span class="trip-card-spend-label">${trip.expense_count} expenses recorded</span></div>
          <div class="people-stack">${people.slice(0, 4).map(person => `<span class="person-dot" title="${escapeHtml(person)}">${escapeHtml(person.trim().slice(0, 1).toUpperCase())}</span>`).join("")}${people.length > 4 ? `<span class="person-dot">+${people.length - 4}</span>` : ""}</div></div>
      </article>`;
    }).join("");
    const empty = state.trips.length === 0;
    $("#empty-state").classList.toggle("hidden", !empty);
    $("#trip-grid").classList.toggle("hidden", empty);
    $$(".trip-card").forEach(card => {
      const open = () => openTrip(card.dataset.trip);
      card.addEventListener("click", open);
      card.addEventListener("keydown", event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); } });
    });
  }
  async function loadDashboard() {
    const trips = await api("/api/trips");
    state.trips = trips;
    state.tripSummaries = {};
    let transferCount = 0;
    await Promise.all(trips.map(async trip => {
      try {
        const [budget, balances] = await Promise.all([
          api(`/api/trips/${encodeURIComponent(trip.trip_id)}/budget`),
          api(`/api/trips/${encodeURIComponent(trip.trip_id)}/balances`),
        ]);
        state.tripSummaries[trip.trip_id] = budget;
        transferCount += balances.settlements.length;
      } catch (_) { /* One unavailable trip should not hide the rest of the workspace. */ }
    }));
    state.dashboardSettlementCount = transferCount;
    renderDashboard();
    setConnection(true);
  }
  function moneyClass(value) { return amountValue(value) > 0 ? "positive" : amountValue(value) < 0 ? "negative" : ""; }
  function renderBalanceRows(balances) {
    return Object.entries(balances || {}).map(([person, amount]) => `<div class="balance-row">
      <div class="mini-avatar">${escapeHtml(person.trim().slice(0, 1).toUpperCase())}</div><div class="balance-name"><strong>${escapeHtml(person)}</strong><span>${amountValue(amount) > 0 ? "Gets back" : amountValue(amount) < 0 ? "Owes" : "All settled"}</span></div>
      <div class="balance-amount ${moneyClass(amount)}">${escapeHtml(amount)}</div></div>`).join("") || `<div class="empty-inline">Add an expense to see everyone's balance.</div>`;
  }
  function renderExpenseRows(expenses, table = false) {
    if (!expenses.length) return `<div class="empty-inline">No expenses yet. Add the first one to get started.</div>`;
    return expenses.map(expense => {
      if (table) return `<div class="expense-row table-row">
        <div class="expense-main"><strong>${escapeHtml(expense.description)}</strong><span>${escapeHtml(expense.paid_by)} paid · ${escapeHtml(formatDate(expense.spent_on))}</span></div>
        <div class="table-cell"><span class="table-category">${escapeHtml(categoryNames[expense.category] || expense.category)}</span></div>
        <div class="table-cell"><strong>${escapeHtml(expense.amount)}</strong><br><span>${expense.amount !== expense.amount_in_trip_currency ? escapeHtml(expense.amount_in_trip_currency) : ""}</span></div>
        <div class="row-actions expense-actions-cell">${expense.has_receipt ? `<button class="icon-button" data-action="receipt" data-id="${escapeHtml(expense.expense_id)}" aria-label="View receipt">▧</button>` : ""}<button class="icon-button" data-action="edit" data-id="${escapeHtml(expense.expense_id)}" aria-label="Edit expense">✎</button><button class="icon-button" data-action="delete" data-id="${escapeHtml(expense.expense_id)}" aria-label="Delete expense">×</button></div>
      </div>`;
      return `<div class="expense-row"><div class="expense-symbol">${({ food: "⌁", accommodation: "⌂", transport: "↗", activities: "◒", groceries: "♧", shopping: "◌", other: "·" })[expense.category] || "·"}</div>
        <div class="expense-main"><strong>${escapeHtml(expense.description)}</strong><span>${escapeHtml(expense.paid_by)} paid · ${escapeHtml(categoryNames[expense.category] || expense.category)} · ${escapeHtml(formatDate(expense.spent_on))}</span></div>
        <div class="expense-trailing">${escapeHtml(expense.amount_in_trip_currency)}<small>${expense.amount !== expense.amount_in_trip_currency ? escapeHtml(expense.amount) : ""}</small></div></div>`;
    }).join("");
  }
  function renderOverview() {
    const suggested = state.balances?.settlements || [];
    const recent = [...state.expenses].reverse().slice(0, 5);
    $("#tab-overview").innerHTML = `<div class="overview-grid">
      <article class="panel-card"><div class="panel-title-row"><h3>Where everyone stands</h3><span class="subtle-label">Net balances</span></div><div class="balance-list">${renderBalanceRows(state.balances?.balances)}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Suggested to settle</h3><button class="text-button" data-goto="settlements">View all</button></div><div class="settlement-list">${suggested.length ? suggested.map(item => `<div class="settlement-row"><div class="mini-avatar">${escapeHtml(item.from.slice(0, 1))}</div><div class="settlement-main"><strong>${escapeHtml(item.from)} <span style="color:#9aa39c;font-weight:400">pays</span> ${escapeHtml(item.to)}</strong><span>Suggested repayment</span></div><span class="settlement-chip">${escapeHtml(item.amount)}</span></div>`).join("") : `<div class="empty-inline">Everyone is settled up. Nice.</div>`}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Recent expenses</h3><button class="text-button" data-goto="expenses">View all</button></div><div class="expense-list">${renderExpenseRows(recent)}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Budget check-in</h3><button class="text-button" data-goto="budget">Manage</button></div>${budgetCompact(state.budget)}</article>
    </div>`;
  }
  function budgetCompact(summary) {
    if (!summary) return `<div class="empty-inline">Budget summary unavailable.</div>`;
    const total = summary.total || {};
    const spent = amountValue(total.spent);
    const limit = total.budget ? amountValue(total.budget) : 0;
    const pct = limit ? Math.min(100, spent / limit * 100) : 0;
    return `<div class="${total.over_budget ? "budget-over" : ""}"><div class="budget-stat-row"><span>Trip spend</span><strong>${escapeHtml(total.spent)}</strong></div>
      <div class="budget-progress"><span style="width:${pct}%"></span></div><div class="budget-stat-row"><span>${total.budget ? `${pct.toFixed(0)}% of ${escapeHtml(total.budget)}` : "No total budget set"}</span><span>${total.remaining ? `${escapeHtml(total.remaining)} left` : ""}</span></div>
      <div style="margin-top:13px">${Object.entries(summary.categories || {}).slice(0, 4).map(([category, item]) => `<div class="budget-category-row"><div class="budget-category-head"><span>${escapeHtml(categoryNames[category] || category)}</span><span>${escapeHtml(item.spent)}${item.budget ? ` / ${escapeHtml(item.budget)}` : ""}</span></div></div>`).join("")}</div></div>`;
  }
  function renderExpenses() {
    $("#tab-expenses").innerHTML = `<article class="panel-card"><div class="panel-title-row"><div><h3>Expense ledger</h3><span class="subtle-label">${state.expenses.length} entries · amounts shown in their original currency</span></div><button class="button button-primary" data-add-expense>＋ Add expense</button></div>
      <div class="expense-table-head"><span>Expense</span><span>Category</span><span>Amount</span><span></span></div><div>${renderExpenseRows(state.expenses, true)}</div></article>`;
    $$("[data-action]", $("#tab-expenses")).forEach(button => button.addEventListener("click", event => {
      event.stopPropagation();
      const expense = state.expenses.find(item => item.expense_id === button.dataset.id);
      if (button.dataset.action === "edit") openExpenseDialog(expense);
      else if (button.dataset.action === "delete") deleteExpense(expense);
      else if (button.dataset.action === "receipt") openReceipt(expense);
    }));
  }
  function renderBudget() {
    const summary = state.budget || { total: { budget: null, spent: "", remaining: null, over_budget: false }, categories: {} };
    const categoryList = [...new Set([...categoriesListFromSummary(summary), ...categories])];
    $("#tab-budget").innerHTML = `<div class="overview-grid"><article class="panel-card"><div class="panel-title-row"><h3>Trip budget</h3><span class="subtle-label">${escapeHtml(summary.currency || state.trip.currency)}</span></div>
      ${budgetLineHtml("total", "Total trip budget", summary.total)}
      <form class="budget-form" data-budget-form><input type="hidden" name="category" value="total"><input name="amount" type="number" min="0.01" step="0.01" placeholder="Set total budget" value="${summary.total?.budget ? amountValue(summary.total.budget) : ""}"><button class="button button-primary">Save</button></form>
      </article><article class="panel-card"><div class="panel-title-row"><h3>Category budgets</h3><span class="subtle-label">Track the things that add up</span></div>
        ${categoryList.map(category => `<div class="budget-category-row"><div class="budget-category-head"><span>${escapeHtml(categoryNames[category] || category)}</span><span>${escapeHtml(summary.categories?.[category]?.spent || `${summary.currency} 0.00`)}</span></div>
          ${budgetLineHtml(category, "", summary.categories?.[category])}
          <form class="budget-form" data-budget-form><input type="hidden" name="category" value="${escapeHtml(category)}"><input name="amount" type="number" min="0.01" step="0.01" placeholder="Set ${escapeHtml(categoryNames[category] || category)} limit" value="${summary.categories?.[category]?.budget ? amountValue(summary.categories[category].budget) : ""}"><button class="button button-secondary">Save</button></form></div>`).join("")}
      </article></div>`;
    $$("[data-budget-form]").forEach(form => form.addEventListener("submit", saveBudget));
  }
  function categoriesListFromSummary(summary) { return Object.keys(summary.categories || {}); }
  function budgetLineHtml(category, label, item) {
    if (!item) return "";
    const limit = amountValue(item.budget);
    const spent = amountValue(item.spent);
    const pct = limit ? Math.min(100, spent / limit * 100) : 0;
    return `<div class="${item.over_budget ? "budget-over" : ""}" style="${category === "total" ? "margin:14px 0 0" : "margin-top:10px"}">${label ? `<div class="budget-stat-row"><span>${label}</span><strong>${escapeHtml(item.spent)}</strong></div>` : ""}<div class="budget-progress"><span style="width:${pct}%"></span></div><div class="budget-stat-row"><span>${item.budget ? `${pct.toFixed(0)}% of ${escapeHtml(item.budget)}` : "No limit set"}</span><span>${item.remaining ? `${escapeHtml(item.remaining)} remaining` : ""}</span></div></div>`;
  }
  function renderSettlements() {
    const balances = state.balances?.balances || {};
    const debtors = Object.entries(balances).filter(([, value]) => amountValue(value) < 0).map(([name]) => name);
    const creditors = Object.entries(balances).filter(([, value]) => amountValue(value) > 0).map(([name]) => name);
    const suggested = state.balances?.settlements || [];
    $("#tab-settlements").innerHTML = `<article class="panel-card"><div class="panel-title-row"><div><h3>Record a repayment</h3><span class="subtle-label">Payments are reflected in everyone's updated balance</span></div></div>
      ${debtors.length && creditors.length ? `<form class="settlement-form" id="settlement-form"><label>Paid by<select name="paid_by">${debtors.map(name => `<option>${escapeHtml(name)}</option>`).join("")}</select></label><label>Paid to<select name="paid_to">${creditors.map(name => `<option>${escapeHtml(name)}</option>`).join("")}</select></label><label>Amount (${escapeHtml(state.trip.currency)})<input name="amount" required type="number" min="0.01" step="0.01" placeholder="0.00"></label><button class="button button-primary">Record payment</button></form>` : `<div class="empty-inline">No payments are due right now.</div>`}
      <div class="panel-title-row" style="margin-top:14px"><h3>Suggested transfers</h3><span class="subtle-label">${suggested.length} remaining</span></div>
      <div class="settlement-list">${suggested.length ? suggested.map(item => `<div class="settlement-row"><div class="mini-avatar">${escapeHtml(item.from.slice(0, 1))}</div><div class="settlement-main"><strong>${escapeHtml(item.from)} pays ${escapeHtml(item.to)}</strong><span>Based on current shared expenses</span></div><span class="settlement-chip">${escapeHtml(item.amount)}</span></div>`).join("") : `<div class="empty-inline">All settled up.</div>`}</div>
      <div class="panel-title-row" style="margin-top:24px"><h3>Payment history</h3></div><div class="settlement-list">${state.settlements.length ? state.settlements.map(payment => `<div class="settlement-row"><div class="mini-avatar">✓</div><div class="settlement-main"><strong>${escapeHtml(payment.paid_by)} paid ${escapeHtml(payment.paid_to)}</strong><span>${escapeHtml(payment.note || "Repayment")} · ${escapeHtml(formatDate(payment.created_at?.slice(0, 10)))}</span></div><span class="settlement-chip">${escapeHtml(payment.amount)}</span></div>`).join("") : `<div class="empty-inline">Recorded repayments will appear here.</div>`}</div></article>`;
    const form = $("#settlement-form");
    if (form) form.addEventListener("submit", submitSettlement);
  }
  function renderTab() {
    $$(".tab").forEach(tab => tab.classList.toggle("active", tab.dataset.tab === state.tab));
    $$(".tab-panel").forEach(panel => panel.classList.toggle("hidden", panel.id !== `tab-${state.tab}`));
    if (state.tab === "overview") renderOverview();
    if (state.tab === "expenses") renderExpenses();
    if (state.tab === "budget") renderBudget();
    if (state.tab === "settlements") renderSettlements();
  }
  async function loadTripDetails() {
    const id = encodeURIComponent(state.trip.trip_id);
    [state.expenses, state.balances, state.budget, state.settlements] = await Promise.all([
      api(`/api/trips/${id}/expenses`), api(`/api/trips/${id}/balances`),
      api(`/api/trips/${id}/budget`), api(`/api/trips/${id}/settlements`),
    ]);
    $("#expense-count").textContent = state.expenses.length;
    $("#trip-name-heading").textContent = state.trip.name;
    $("#trip-meta").textContent = `${state.trip.participants.join(" · ")}  ·  ${state.trip.currency} reporting currency`;
    $("#trip-emoji").textContent = icons[(state.trips.findIndex(item => item.trip_id === state.trip.trip_id) + icons.length) % icons.length];
    renderTab();
  }
  async function openTrip(tripId) {
    state.trip = state.trips.find(item => item.trip_id === tripId);
    if (!state.trip) return;
    state.tab = "overview";
    $("#dashboard-view").classList.add("hidden");
    $("#trip-view").classList.remove("hidden");
    $("#crumb-current").textContent = state.trip.name;
    try { await loadTripDetails(); }
    catch (error) { showToast(error.message, true); }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  async function returnDashboard() {
    state.trip = null;
    $("#trip-view").classList.add("hidden");
    $("#dashboard-view").classList.remove("hidden");
    $("#crumb-current").textContent = "My trips";
    try { await loadDashboard(); } catch (error) { showToast(error.message, true); }
  }
  async function refreshCurrent() {
    if (state.trip) {
      try { await loadTripDetails(); await loadDashboard(); }
      catch (error) { showToast(error.message, true); }
    } else {
      try { await loadDashboard(); } catch (error) { showToast(error.message, true); }
    }
  }
  function showTripDialog() { $("#trip-error").textContent = ""; $("#trip-dialog").showModal(); }
  function showExpenseDialog() {
    state.editing = null;
    openExpenseDialog(null);
  }
  function openExpenseDialog(expense) {
    state.editing = expense || null;
    const editing = Boolean(expense);
    $("#expense-error").textContent = "";
    $("#expense-dialog-title").textContent = editing ? "Edit expense" : "Add an expense";
    $("#save-expense-submit").innerHTML = editing ? "Save changes <span>→</span>" : "Save expense <span>→</span>";
    $("#expense-description").value = expense?.description || "";
    $("#expense-amount").value = expense ? amountValue(expense.amount).toFixed(2) : "";
    $("#expense-currency").value = expense?.amount?.slice(0, 3) || state.trip.currency;
    $("#expense-payer").innerHTML = state.trip.participants.map(person => `<option value="${escapeHtml(person)}" ${expense?.paid_by === person ? "selected" : ""}>${escapeHtml(person)}</option>`).join("");
    $("#expense-category").value = expense?.category || "food";
    $("#expense-date").value = expense?.spent_on || new Date().toISOString().slice(0, 10);
    const splitNames = expense ? Object.keys(expense.split) : state.trip.participants;
    const shareValues = Object.values(expense?.split || {}).map(amountValue);
    const isUnequal = shareValues.length > 1 && Math.max(...shareValues) - Math.min(...shareValues) > 0.0101;
    const mode = isUnequal ? "custom" : "equal";
    $("#split-mode").value = mode;
    renderSplitPeople(expense?.split || null);
    $("#expense-receipt").value = "";
    $("#remove-receipt").checked = false;
    $("#remove-receipt-wrap").classList.toggle("hidden", !expense?.has_receipt);
    updateExchangeRate(expense?.exchange_rate_to_trip);
    $("#expense-dialog").showModal();
  }
  function renderSplitPeople(existingShares = null) {
    const custom = $("#split-mode").value === "custom";
    const existingNames = existingShares ? Object.keys(existingShares) : state.trip.participants;
    $("#split-people").innerHTML = state.trip.participants.map(person => {
      const selected = existingNames.some(name => name.toLowerCase() === person.toLowerCase());
      const shareValue = existingShares?.[person] ? amountValue(existingShares[person]).toFixed(2) : "";
      return `<label class="split-person"><input type="checkbox" data-person="${escapeHtml(person)}" ${selected ? "checked" : ""}><span>${escapeHtml(person)}</span>${custom ? `<input type="number" data-share="${escapeHtml(person)}" min="0" step="0.01" placeholder="0.00" value="${shareValue}" aria-label="${escapeHtml(person)} share">` : ""}</label>`;
    }).join("");
  }
  function updateExchangeRate(existingRate) {
    const foreign = $("#expense-currency").value.trim().toUpperCase() !== state.trip.currency;
    $("#exchange-rate-wrap").classList.toggle("hidden", !foreign);
    $("#expense-rate").required = foreign;
    $("#expense-rate").value = foreign ? (existingRate || "") : "1";
  }
  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = () => reject(new Error("Could not read the receipt image."));
      reader.readAsDataURL(file);
    });
  }
  async function saveExpense(event) {
    event.preventDefault();
    const submit = $("#save-expense-submit");
    submit.disabled = true;
    $("#expense-error").textContent = "";
    try {
      const selected = $$("#split-people [data-person]").filter(input => input.checked).map(input => input.dataset.person);
      if (!selected.length) throw new Error("Choose at least one person to split this expense.");
      const body = {
        description: $("#expense-description").value.trim(), amount: $("#expense-amount").value,
        currency: $("#expense-currency").value.trim().toUpperCase(), paid_by: $("#expense-payer").value,
        category: $("#expense-category").value, spent_on: $("#expense-date").value,
        exchange_rate_to_trip: $("#expense-currency").value.trim().toUpperCase() === state.trip.currency ? "1" : $("#expense-rate").value,
      };
      if ($("#split-mode").value === "custom") {
        const shares = {};
        $$("#split-people [data-share]").forEach(input => { if (selected.includes(input.dataset.share) && input.value) shares[input.dataset.share] = input.value; });
        body.shares = shares;
      } else body.split_among = selected;
      const file = $("#expense-receipt").files[0];
      if (file) {
        if (file.size > 5 * 1024 * 1024) throw new Error("Receipt images must be 5 MB or smaller.");
        body.receipt_base64 = await readFileAsBase64(file);
        body.receipt_mime_type = file.type;
      }
      if (state.editing) {
        body.remove_receipt = $("#remove-receipt").checked;
        await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/expenses/${encodeURIComponent(state.editing.expense_id)}`, { method: "PATCH", body: JSON.stringify(body) });
      } else {
        await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/expenses`, { method: "POST", body: JSON.stringify(body) });
      }
      $("#expense-dialog").close();
      showToast(state.editing ? "Expense updated." : "Expense added.");
      await loadTripDetails();
    } catch (error) { $("#expense-error").textContent = error.message; }
    finally { submit.disabled = false; }
  }
  async function deleteExpense(expense) {
    if (!confirm(`Delete “${expense.description}”? This also removes its receipt.`)) return;
    try {
      await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/expenses/${encodeURIComponent(expense.expense_id)}`, { method: "DELETE" });
      showToast("Expense deleted."); await loadTripDetails();
    } catch (error) { showToast(error.message, true); }
  }
  async function openReceipt(expense) {
    try {
      const receipt = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/expenses/${encodeURIComponent(expense.expense_id)}/receipt`);
      $("#receipt-image").src = `data:${receipt.mime_type};base64,${receipt.data_base64}`;
      $("#receipt-caption").textContent = expense.description;
      $("#receipt-dialog").showModal();
    } catch (error) { showToast(error.message, true); }
  }
  async function saveBudget(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const amount = form.elements.amount.value;
    if (!amount) return;
    try {
      await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/budget`, { method: "PUT", body: JSON.stringify({ category: form.elements.category.value, amount }) });
      showToast("Budget updated."); await loadTripDetails();
    } catch (error) { showToast(error.message, true); }
  }
  async function submitSettlement(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const body = Object.fromEntries(new FormData(form).entries());
    try {
      await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/settlements`, { method: "POST", body: JSON.stringify(body) });
      showToast("Repayment recorded."); await loadTripDetails();
    } catch (error) { showToast(error.message, true); }
  }
  async function createTrip(event) {
    event.preventDefault();
    const button = $("#create-trip-submit");
    button.disabled = true; $("#trip-error").textContent = "";
    try {
      const participants = $("#trip-people-input").value.split(",").map(name => name.trim()).filter(Boolean);
      const trip = await api("/api/trips", { method: "POST", body: JSON.stringify({ name: $("#trip-name-input").value.trim(), participants, currency: $("#trip-currency-input").value.trim().toUpperCase() }) });
      $("#trip-dialog").close(); $("#trip-form").reset(); $("#trip-currency-input").value = "USD";
      showToast("Trip created."); await loadDashboard(); await openTrip(trip.trip_id);
    } catch (error) { $("#trip-error").textContent = error.message; }
    finally { button.disabled = false; }
  }
  async function addParticipant() {
    const tripId = state.trip.trip_id;
    const name = prompt("Who should join this trip?");
    if (!name?.trim()) return;
    try {
      await api(`/api/trips/${encodeURIComponent(tripId)}/participants`, { method: "POST", body: JSON.stringify({ name: name.trim() }) });
      showToast(`${name.trim()} added to the trip.`); await loadDashboard(); await openTrip(tripId);
    } catch (error) { showToast(error.message, true); }
  }
  async function exportCsv() {
    try {
      const result = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/export.csv`);
      const url = URL.createObjectURL(new Blob([result.csv], { type: "text/csv;charset=utf-8" }));
      const anchor = document.createElement("a"); anchor.href = url; anchor.download = result.filename || "trip-expenses.csv"; anchor.click(); URL.revokeObjectURL(url);
      showToast("CSV export downloaded.");
    } catch (error) { showToast(error.message, true); }
  }

  $("#today-label").textContent = new Date().toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  $("#new-trip-button").addEventListener("click", showTripDialog);
  $("#empty-create-button").addEventListener("click", showTripDialog);
  $("#trip-form").addEventListener("submit", createTrip);
  $("#expense-form").addEventListener("submit", saveExpense);
  $("#expense-currency").addEventListener("input", () => updateExchangeRate());
  $("#expense-receipt").addEventListener("change", () => { if ($("#expense-receipt").files[0]) $("#remove-receipt").checked = false; });
  $("#receipt-close").addEventListener("click", () => $("#receipt-dialog").close());
  $("#split-mode").addEventListener("change", () => renderSplitPeople(state.editing?.split || null));
  $("#add-expense-button").addEventListener("click", showExpenseDialog);
  $("#add-person-button").addEventListener("click", addParticipant);
  $("#export-button").addEventListener("click", exportCsv);
  $("#back-to-trips").addEventListener("click", returnDashboard);
  $("#refresh-button").addEventListener("click", refreshCurrent);
  $("#nav-trips").addEventListener("click", returnDashboard);
  $("#settings-button").addEventListener("click", () => showConnection());
  $("#avatar-settings").addEventListener("click", () => showConnection());
  $$(".tab").forEach(tab => tab.addEventListener("click", () => { state.tab = tab.dataset.tab; renderTab(); }));
  $("#trip-view").addEventListener("click", event => {
    const target = event.target.closest("[data-goto]");
    if (target) { state.tab = target.dataset.goto; renderTab(); }
    if (event.target.closest("[data-add-expense]")) showExpenseDialog();
  });
  $("#connection-form").addEventListener("submit", async event => {
    event.preventDefault();
    const button = $("#connect-button"); button.disabled = true; $("#connection-error").textContent = "";
    state.base = $("#server-url").value.trim().replace(/\/$/, "");
    state.token = $("#server-token").value.trim();
    try {
      await loadDashboard();
      sessionStorage.setItem("budget_splitter_url", state.base);
      sessionStorage.setItem("budget_splitter_token", state.token);
      $("#connection-dialog").close(); showToast("Connected to your trip workspace.");
    } catch (error) { $("#connection-error").textContent = error.message; setConnection(false); }
    finally { button.disabled = false; }
  });
  if (!state.token) showConnection();
  else loadDashboard().catch(() => showConnection(true));
})();
