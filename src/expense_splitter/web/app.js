(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const state = {
    base: location.origin,
    token: sessionStorage.getItem("budget_splitter_token") || "",
    demo: new URLSearchParams(location.search).get("demo") === "1",
    trips: [], trip: null, expenses: [], balances: null, budget: null, settlements: [],
    tab: "overview", editing: null, toastTimer: null, expenseQuery: "", expenseCategory: "all", user: null,
    comments: [], itinerary: [], personBudgets: {}, activity: [], recurring: [], contacts: [], deliveryStatus: { email_configured: false, sms_configured: false }, tripRole: null, notifications: [], tripSettings: { approval_required: false }, claimableTrips: [],
  };
  const themeStorageKey = "budget_splitter_theme";
  const availableThemes = new Set(["postcard", "coastal", "lavender", "midnight"]);
  let authMode = "login";
  const actionFragment = new URLSearchParams(location.hash.slice(1));
  const pageQuery = new URLSearchParams(location.search);
  const incomingInvite = actionFragment.get("invite") || pageQuery.get("invite");
  if (incomingInvite) {
    sessionStorage.setItem("budget_splitter_pending_invite", incomingInvite);
    pageQuery.delete("invite");
    history.replaceState(null, "", location.pathname + (pageQuery.toString() ? "?" + pageQuery.toString() : ""));
  }
  const accountAction = ["verify", "reset"].includes(actionFragment.get("account-action"))
    ? { mode: actionFragment.get("account-action"), token: actionFragment.get("token") || "" } : null;
  if (accountAction) history.replaceState(null, "", location.pathname + location.search);
  const categories = ["food", "accommodation", "transport", "activities", "groceries", "shopping", "other"];
  const outboxKey = "budget_splitter_offline_expenses";
  let offlineSyncRunning = false;
  const categoryNames = { food: "Food & dining", accommodation: "Accommodation", transport: "Transport", activities: "Activities", groceries: "Groceries", shopping: "Shopping", other: "Other" };
  const icons = ["✈", "☼", "⌂", "↗", "◒", "♧"];
  let currencyOptions = [];
  const fallbackCurrencies = ("AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWL").split(" ");
  const currencyDisplayNames = new Intl.DisplayNames([navigator.language || "en"], { type: "currency" });
  async function loadCurrencyOptions() {
    let codes = [];
    try {
      const response = await fetch("https://api.frankfurter.dev/v2/currencies");
      if (!response.ok) throw new Error("Currency list unavailable");
      const payload = await response.json();
      codes = (Array.isArray(payload) ? payload.map(item => typeof item === "string" ? item : item.code || item.currency || item.id) : Object.keys(payload))
        .filter(code => typeof code === "string" && /^[A-Z]{3}$/i.test(code)).map(code => code.toUpperCase());
    } catch {
      codes = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("currency") : fallbackCurrencies;
    }
    codes = [...new Set([...codes, ...fallbackCurrencies])].sort();
    applyCurrencyOptions(codes);
  }
  function applyCurrencyOptions(codes) {
    currencyOptions = [...new Set([...codes, ...fallbackCurrencies])].sort().map(code => {
      let name;
      try { name = currencyDisplayNames.of(code); } catch { name = code; }
      return { code, name: name && name !== code ? name : code };
    });
    ["#trip-currency-input", "#expense-currency"].forEach(selector => {
      const select = $(selector);
      if (!select) return;
      const selected = select.value || (selector === "#trip-currency-input" ? "USD" : state.trip?.currency || "USD");
      select.innerHTML = currencyOptions.map(item => `<option value="${item.code}">${item.code} — ${escapeHtml(item.name)}</option>`).join("");
      select.value = currencyOptions.some(item => item.code === selected) ? selected : "USD";
    });
  }
  function currencySelectOptions(selected) {
    return currencyOptions.map(item => `<option value="${item.code}" ${item.code === selected ? "selected" : ""}>${item.code} — ${escapeHtml(item.name)}</option>`).join("");
  }
  function currencyPreferenceKey(person) { return `budget_splitter_currency_${state.trip.trip_id}_${person}`; }

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  }
  function applyTheme(theme, persist = true) {
    const selected = availableThemes.has(theme) ? theme : "postcard";
    document.body.dataset.theme = selected;
    syncNativeTheme();
    if (persist) {
      try { localStorage.setItem(themeStorageKey, selected); } catch { /* Keep the selection for this page even when storage is unavailable. */ }
    }
    $$("[data-theme-choice]").forEach(button => {
      const active = button.dataset.themeChoice === selected;
      button.setAttribute("aria-pressed", String(active));
    });
  }
  function syncNativeTheme() {
    const color = getComputedStyle(document.body).getPropertyValue("--android-bar").trim();
    if (color && window.BudgetNative) window.BudgetNative.postMessage(JSON.stringify({ type: "theme", color }));
  }
  const zeroDigitCurrencies = new Set("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF".split(" "));
  const threeDigitCurrencies = new Set("BHD IQD JOD KWD LYD OMR TND".split(" "));
  function currencyDigits(code) {
    return zeroDigitCurrencies.has(code) ? 0 : threeDigitCurrencies.has(code) ? 3 : ["CLF", "UYW"].includes(code) ? 4 : 2;
  }
  function formatCurrencyValue(value, code) { return Number(value).toFixed(currencyDigits(code)); }
  function amountValue(money) {
    const match = String(money ?? "").match(/(-?\d[\d,]*(?:\.\d+)?)/);
    return match ? Number(match[1].replaceAll(",", "")) : 0;
  }
  function formatDate(value) {
    if (!value) return "";
    return new Date(`${value}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  function localDateValue(date = new Date()) {
    const pad = value => String(value).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }
  function formatExpenseDate(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value || "")) return "";
    const date = new Date(`${value}T12:00:00`);
    if (Number.isNaN(date.getTime()) || localDateValue(date) !== value) return "";
    return date.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" });
  }
  function updateExpenseDateDay() {
    $("#expense-date-day").textContent = formatExpenseDate($("#expense-date").value) || "Choose a date";
  }
  let calendarMonth = null;
  let calendarFocus = null;
  function calendarDate(value) {
    return formatExpenseDate(value) ? new Date(`${value}T12:00:00`) : null;
  }
  function closeExpenseCalendar(returnFocus = false) {
    $("#expense-calendar").hidden = true;
    $("#expense-date-field").classList.remove("calendar-open");
    $("#expense-date-trigger").setAttribute("aria-expanded", "false");
    if (returnFocus) $("#expense-date-trigger").focus();
  }
  function renderExpenseCalendar(focusDay = false) {
    if (!calendarMonth || !calendarFocus) return;
    const year = calendarMonth.getFullYear(), month = calendarMonth.getMonth();
    $("#calendar-month").textContent = calendarMonth.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    const weekdays = $("#calendar-weekdays");
    weekdays.replaceChildren();
    for (let i = 0; i < 7; i++) {
      const label = document.createElement("span");
      label.textContent = new Date(2024, 0, 1 + i, 12).toLocaleDateString(undefined, { weekday: "short" });
      weekdays.append(label);
    }
    const days = $("#calendar-days");
    days.replaceChildren();
    const offset = (new Date(year, month, 1, 12).getDay() + 6) % 7;
    const count = new Date(year, month + 1, 0, 12).getDate();
    const selected = $("#expense-date").value, today = localDateValue();
    for (let i = 0; i < offset; i++) {
      const spacer = document.createElement("span");
      spacer.setAttribute("aria-hidden", "true");
      days.append(spacer);
    }
    for (let day = 1; day <= count; day++) {
      const date = new Date(year, month, day, 12), value = localDateValue(date);
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = String(day);
      button.dataset.date = value;
      button.setAttribute("aria-label", date.toLocaleDateString(undefined, { dateStyle: "full" }));
      button.setAttribute("aria-pressed", String(value === selected));
      if (value === today) button.setAttribute("aria-current", "date");
      button.tabIndex = value === localDateValue(calendarFocus) ? 0 : -1;
      button.addEventListener("click", () => chooseExpenseDate(value));
      days.append(button);
    }
    if (focusDay) days.querySelector('[tabindex="0"]')?.focus();
  }
  function openExpenseCalendar() {
    calendarFocus = calendarDate($("#expense-date").value) || calendarDate(localDateValue());
    calendarMonth = new Date(calendarFocus.getFullYear(), calendarFocus.getMonth(), 1, 12);
    $("#expense-calendar").hidden = false;
    $("#expense-date-field").classList.add("calendar-open");
    $("#expense-date-trigger").setAttribute("aria-expanded", "true");
    renderExpenseCalendar(true);
  }
  function chooseExpenseDate(value) {
    $("#expense-date").value = value;
    updateExpenseDateDay();
    closeExpenseCalendar(true);
  }
  function moveCalendarMonth(delta, focusDay = false) {
    if (!calendarMonth || !calendarFocus) return;
    const target = new Date(calendarMonth.getFullYear(), calendarMonth.getMonth() + delta, 1, 12);
    if (target.getFullYear() < 1000 || target.getFullYear() > 9999) return;
    const last = new Date(target.getFullYear(), target.getMonth() + 1, 0, 12).getDate();
    calendarFocus = new Date(target.getFullYear(), target.getMonth(), Math.min(calendarFocus.getDate(), last), 12);
    calendarMonth = target;
    renderExpenseCalendar(focusDay);
  }
  function handleCalendarKeys(event) {
    if (event.key === "Escape") {
      if ($("#expense-calendar").hidden) return;
      event.preventDefault(); event.stopPropagation(); closeExpenseCalendar(true); return;
    }
    const button = event.target.closest("[data-date]");
    if (!button) return;
    const date = calendarDate(button.dataset.date);
    if (!date) return;
    if (event.key === "PageUp" || event.key === "PageDown") {
      event.preventDefault(); calendarFocus = date;
      moveCalendarMonth(event.key === "PageUp" ? -1 : 1, true); return;
    }
    const delta = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7,
      Home: -((date.getDay() + 6) % 7), End: 6 - ((date.getDay() + 6) % 7) }[event.key];
    if (delta === undefined) return;
    event.preventDefault();
    date.setDate(date.getDate() + delta);
    if (date.getFullYear() < 1000 || date.getFullYear() > 9999) return;
    calendarFocus = date;
    calendarMonth = new Date(date.getFullYear(), date.getMonth(), 1, 12);
    renderExpenseCalendar(true);
  }
  function showToast(message, error = false) {
    const toast = $("#toast");
    toast.textContent = message;
    toast.style.background = error ? "#874b43" : "#203c2b";
    toast.classList.add("show");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove("show"), 3000);
  }
  function pendingExpenses() {
    try { return JSON.parse(localStorage.getItem(outboxKey) || "[]"); } catch { return []; }
  }
  function updateOfflineBanner() {
    const owner = state.user?.id;
    const queue = pendingExpenses();
    const mine = owner ? queue.filter(item => item.owner_id === owner) : [];
    const legacy = owner ? queue.filter(item => !item.owner_id && state.trips.some(trip => trip.trip_id === item.trip_id)) : [];
    const banner = $("#offline-outbox");
    banner.classList.toggle("hidden", !mine.length && !legacy.length);
    $("#offline-outbox-message").textContent = [
      mine.length ? `${mine.length} expense(s) waiting to sync.` : "",
      legacy.length ? `${legacy.length} older unassigned entry/entries for your trips.` : "",
    ].filter(Boolean).join(" ");
    $("#offline-retry").classList.toggle("hidden", !mine.length);
    $("#offline-recover").classList.toggle("hidden", !legacy.length);
  }
  async function syncOfflineExpenses() {
    const owner = state.user?.id, token = state.token;
    if (!owner || offlineSyncRunning || !navigator.onLine) return;
    const queue = pendingExpenses().filter(item => item.owner_id === owner);
    if (!queue.length) { updateOfflineBanner(); return; }
    offlineSyncRunning = true;
    const synced = new Set();
    try {
      for (const item of queue) {
        if (state.user?.id !== owner || state.token !== token) break;
        try {
          await api(`/api/trips/${encodeURIComponent(item.trip_id)}/expenses`, {
            method: "POST", body: JSON.stringify(item.body),
            headers: { "X-Account-Id": owner, ...(token ? { Authorization: `Bearer ${token}` } : {}) },
          });
          synced.add(item.queue_id);
        } catch { /* Keep this entry for a later retry. */ }
      }
      const remaining = pendingExpenses().filter(item => item.owner_id !== owner || !synced.has(item.queue_id));
      localStorage.setItem(outboxKey, JSON.stringify(remaining));
      if (synced.size && state.user?.id === owner) {
        showToast(`${synced.size} offline expense(s) synced.`);
        if (state.trip && queue.some(item => synced.has(item.queue_id) && item.trip_id === state.trip.trip_id)) await loadTripDetails();
      }
    } finally {
      offlineSyncRunning = false;
      updateOfflineBanner();
      if (state.user?.id && state.user.id !== owner) void syncOfflineExpenses();
    }
  }
  async function api(path, options = {}) {
    if (state.demo) return demoApi(path, options);
    const requestToken = options.headers?.Authorization || (state.token ? `Bearer ${state.token}` : "");
    const response = await fetch(`${state.base.replace(/\/$/, "")}${path}`, {
      ...options,
      headers: { ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}), ...(options.headers || {}) },
    });
    const type = response.headers.get("content-type") || "";
    const payload = type.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) {
      if (response.status === 401 && requestToken === `Bearer ${state.token}`) {
        state.token = "";
        sessionStorage.removeItem("budget_splitter_token");
        showAuthPage("Your session expired. Please sign in again.");
      }
      throw new Error(payload?.error || payload?.detail || `Request failed (${response.status})`);
    }
    return payload;
  }
  const demoTripId = "demo-kyoto-trip";
  const demoExpenses = [
    { expense_id: "demo-hotel", description: "Hotel · 3 nights", amount: "INR 12,000.00", amount_in_trip_currency: "INR 12,000.00", paid_by: "Alice", split: { Alice: "INR 4,000.00", Ben: "INR 4,000.00", Cara: "INR 4,000.00" }, exchange_rate_to_trip: "1", category: "accommodation", spent_on: "2026-12-01", has_receipt: false },
    { expense_id: "demo-taxi", description: "Airport taxi", amount: "INR 1,800.00", amount_in_trip_currency: "INR 1,800.00", paid_by: "Ben", split: { Ben: "INR 900.00", Cara: "INR 900.00" }, exchange_rate_to_trip: "1", category: "transport", spent_on: "2026-12-02", has_receipt: false },
    { expense_id: "demo-dinner", description: "Dinner in Gion", amount: "EUR 90.00", amount_in_trip_currency: "INR 8,280.00", paid_by: "Cara", split: { Alice: "EUR 30.00", Ben: "EUR 20.00", Cara: "EUR 40.00" }, exchange_rate_to_trip: "92", category: "food", spent_on: "2026-12-03", has_receipt: false },
  ];
  const demoBudget = { trip_id: demoTripId, currency: "INR", total: { budget: "INR 50,000.00", spent: "INR 22,080.00", remaining: "INR 27,920.00", over_budget: false }, categories: {
    accommodation: { budget: "INR 15,000.00", spent: "INR 12,000.00", remaining: "INR 3,000.00", over_budget: false },
    food: { budget: "INR 12,000.00", spent: "INR 8,280.00", remaining: "INR 3,720.00", over_budget: false },
    transport: { budget: "INR 5,000.00", spent: "INR 1,800.00", remaining: "INR 3,200.00", over_budget: false },
  } };
  function demoApi(path, options) {
    if (options.method && options.method !== "GET") throw new Error("Preview mode is read-only.");
    if (path === "/api/about") return { app_name: "Budget Splitter", tagline: "Good trips, clear tabs.", description: "A calmer way to plan trips, track shared costs, and settle up together.", founder_name: "", founder_title: "", founder_bio: "", github_url: "", contact_email: "" };
    if (path === "/api/trips") return [{ trip_id: demoTripId, name: "Kyoto with friends", currency: "INR", participants: ["Alice", "Ben", "Cara"], expense_count: demoExpenses.length }];
    if (path === "/api/trips?summary=1") return { trips: demoApi("/api/trips", {}), summaries: { [demoTripId]: demoBudget }, settlement_count: 2 };
    if (path.endsWith("/expenses")) return demoExpenses;
    if (path.endsWith("/balances")) return { trip_id: demoTripId, trip_name: "Kyoto with friends", reporting_currency: "INR", balances: { Alice: "INR 5,240.00", Ben: "INR -4,940.00", Cara: "INR -300.00" }, settlements: [{ from: "Ben", to: "Alice", amount: "INR 4,940.00" }, { from: "Cara", to: "Alice", amount: "INR 300.00" }] };
    if (path.endsWith("/budget")) return demoBudget;
    if (path.endsWith("/settlements")) return [];
    if (path.endsWith("/itinerary") || path.endsWith("/comments") || path.endsWith("/activity")) return [];
    if (path.endsWith("/person-budgets")) return {};
    if (path.endsWith("/recurring")) return [];
    if (path.endsWith("/membership")) return { role: "workspace_admin" };
    if (path.endsWith("/workspace")) return { role: "workspace_admin", expenses: demoExpenses,
      balances: demoApi(path.replace(/workspace$/, "balances"), {}), budget: demoBudget };
    if (path.endsWith("/settings")) return { approval_required: false };
    if (path.endsWith("/delivery-status")) return { email_configured: false, sms_configured: false };
    if (path.endsWith("/export.csv")) return { filename: "Kyoto-with-friends.csv", csv: "date,description,category,paid_by,amount,currency\n2026-12-01,Hotel - 3 nights,accommodation,Alice,12000.00,INR\n2026-12-02,Airport taxi,transport,Ben,1800.00,INR\n2026-12-03,Dinner in Gion,food,Cara,90.00,EUR\n" };
    throw new Error("This action is not available in the read-only preview.");
  }
  function showAuthPage(message = "") {
    $("#auth-page").classList.remove("hidden");
    $(".app-shell").classList.add("hidden");
    $("#auth-error").textContent = message;
  }
  function setAuthMode(mode) {
    authMode = mode;
    const registering = mode === "register";
    const action = mode === "verify" || mode === "reset";
    const forgot = mode === "forgot";
    $("#auth-email").closest("label").classList.toggle("hidden", action);
    $("#auth-email").required = !action;
    $("#auth-password").closest("label").classList.toggle("hidden", forgot);
    $("#auth-password").required = !forgot;
    $("#auth-forgot").classList.toggle("hidden", mode !== "login");
    $("#auth-name-wrap").classList.toggle("hidden", !registering);
    $("#auth-code-wrap").classList.toggle("hidden", !registering);
    $("#auth-name").required = registering;
    $("#auth-password").autocomplete = registering || mode === "reset" ? "new-password" : "current-password";
    $("#auth-kicker").textContent = registering ? "START YOUR SHARED WORKSPACE" : "WELCOME BACK";
    $("#auth-title").textContent = registering ? "Create your account" : "Sign in to your trips";
    $("#auth-subtitle").textContent = registering ? "Bring your group’s plans and expenses together." : "Pick up where your group left off.";
    $("#auth-submit").innerHTML = registering ? "Create account <span>→</span>" : "Sign in <span>→</span>";
    $("#auth-switch-copy").innerHTML = registering
      ? 'Already have an account? <button type="button" id="auth-switch">Sign in</button>'
      : 'New to Budget Splitter? <button type="button" id="auth-switch">Create an account</button>';
    if (forgot || action) {
      const details = {
        forgot: ["Reset your password", "Enter your account email to request a reset link.", "Send reset link"],
        reset: ["Choose a new password", "Use at least 10 characters.", "Update password"],
        verify: ["Verify your email", "Enter the password you used to create your account.", "Verify email"]
      }[mode];
      $("#auth-title").textContent = details[0];
      $("#auth-subtitle").textContent = details[1];
      $("#auth-submit").textContent = details[2];
      $("#auth-switch-copy").innerHTML = '<button type="button" id="auth-switch">Back to sign in</button>';
    }
    bindAuthSwitch();
    $("#auth-error").textContent = "";
    $("#auth-status").textContent = "";
    $("#auth-form").reset();
    $(action ? "#auth-password" : "#auth-email").focus({ preventScroll: true });
  }
  function bindAuthSwitch() {
    $("#auth-switch").addEventListener("click", () => {
      if (accountAction) accountAction.token = "";
      setAuthMode(authMode === "login" ? "register" : "login");
    });
  }
  function showClaimTripDialog() {
    $("#claim-trip-error").textContent = ""; $("#claim-admin-token").value = "";
    $("#join-invite-link").value = "";
    $("#claim-trip-select-wrap").classList.add("hidden"); $("#claim-person-wrap").classList.add("hidden"); $("#claim-trip-submit").classList.add("hidden");
    $("#claim-trip-dialog").showModal();
  }
  async function loadClaimableTrips() {
    const button = $("#load-claim-trips"); button.disabled = true; $("#claim-trip-error").textContent = "";
    try {
      const response = await fetch(`${state.base}/api/claimable-trips`, { headers: { Authorization: `Bearer ${$("#claim-admin-token").value.trim()}` } });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "Could not load trips with that workspace token.");
      state.claimableTrips = payload;
      if (!payload.length) throw new Error("There are no unclaimed workspace trips to link.");
      $("#claim-trip-select").innerHTML = payload.map(item => `<option value="${escapeHtml(item.trip_id)}">${escapeHtml(item.name)} · ${escapeHtml(item.currency)}</option>`).join("");
      $("#claim-trip-select-wrap").classList.remove("hidden");
      $("#claim-trip-select").onchange = updateClaimPeople;
      updateClaimPeople();
    } catch (error) { $("#claim-trip-error").textContent = error.message; }
    finally { button.disabled = false; }
  }
  function updateClaimPeople() {
    const trip = state.claimableTrips.find(item => item.trip_id === $("#claim-trip-select").value);
    $("#claim-person-select").innerHTML = (trip?.participants || []).map(name => `<option>${escapeHtml(name)}</option>`).join("");
    $("#claim-person-wrap").classList.toggle("hidden", !trip?.participants?.length);
    $("#claim-trip-submit").classList.toggle("hidden", !trip?.participants?.length);
  }
  async function claimTrip(event) {
    if (event.submitter?.value === "cancel") return;
    event.preventDefault(); const tripId = $("#claim-trip-select").value;
    try {
      await api(`/api/trips/${encodeURIComponent(tripId)}/claim`, { method: "POST", headers: { "X-Workspace-Token": $("#claim-admin-token").value.trim() }, body: JSON.stringify({ participant_name: $("#claim-person-select").value }) });
      $("#claim-trip-dialog").close(); await loadDashboard(); await openTrip(tripId); showToast("Existing trip linked to your account.");
    } catch (error) { $("#claim-trip-error").textContent = error.message; }
  }
  async function joinTripByLink() {
    const button = $("#join-invite-button");
    const input = $("#join-invite-link").value.trim();
    let token = input;
    try {
      if (/^https?:\/\//i.test(input)) {
        const url = new URL(input);
        if (url.origin !== location.origin) throw new Error("Use an invitation link from this Budget Splitter server.");
        token = new URLSearchParams(url.hash.slice(1)).get("invite") || url.searchParams.get("invite") || "";
      }
      if (!/^[A-Za-z0-9_-]{20,128}$/.test(token)) throw new Error("Paste a valid trip invitation link or code.");
      button.disabled = true;
      $("#claim-trip-error").textContent = "";
      const joined = await api("/api/invites/accept", { method: "POST", body: JSON.stringify({ token }) });
      $("#claim-trip-dialog").close();
      await loadDashboard();
      await openTrip(joined.trip_id);
      showToast("Trip linked to your account.");
    } catch (error) { $("#claim-trip-error").textContent = error.message; }
    finally { button.disabled = false; }
  }
  async function authenticateAccount(operation) {
    const button = $("#auth-submit");
    const error = $("#auth-error"); error.textContent = "";
    state.base = location.origin;
    button.disabled = true;
    try {
      const body = { email: $("#auth-email").value.trim(), password: $("#auth-password").value };
      if (operation === "register") {
        body.display_name = $("#auth-name").value.trim();
        body.registration_code = $("#auth-code").value;
      }
      const response = await fetch(`${state.base}/api/auth/${operation}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Could not sign in.");
      if (result.verification_required) {
        setAuthMode("login");
        $("#auth-status").textContent = result.status + " Open the link and enter your password.";
        return;
      }
      state.token = result.token; state.user = result.user;
      sessionStorage.setItem("budget_splitter_token", state.token);
      if (window.BudgetNative) window.BudgetNative.postMessage(JSON.stringify({ type: "session" }));
      await loadDashboard();
      $("#auth-page").classList.add("hidden");
      $(".app-shell").classList.remove("hidden");
      updateProfileUI();
      const hadInvite = Boolean(sessionStorage.getItem("budget_splitter_pending_invite"));
      try { await acceptPendingInvite(); }
      catch (inviteFailure) { showToast(inviteFailure.message || "This invite link could not be accepted.", true); }
      if (!hadInvite) showToast(`Welcome, ${result.user.display_name}.`);
    } catch (failure) {
      state.token = "";
      sessionStorage.removeItem("budget_splitter_token");
      error.textContent = failure instanceof TypeError
        ? "Could not reach that server. Check the address and make sure the server is running."
        : failure.message;
    }
    finally { button.disabled = false; }
  }
  async function submitAccountAction() {
    const button = $("#auth-submit");
    $("#auth-error").textContent = "";
    $("#auth-status").textContent = "";
    button.disabled = true;
    try {
      const body = authMode === "forgot" ? { email: $("#auth-email").value.trim() }
        : { token: accountAction?.token || "", password: $("#auth-password").value };
      const response = await fetch(`${location.origin}/api/auth/${authMode}`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Could not complete this request.");
      if (accountAction && authMode !== "forgot") accountAction.token = "";
      setAuthMode("login");
      $("#auth-status").textContent = result.status;
    } catch (error) {
      $("#auth-error").textContent = error instanceof TypeError ? "Could not reach the server." : error.message;
    } finally { button.disabled = false; }
  }
  function setConnection(online) {
    updateProfileUI();
  }
  function updateProfileUI() {
    const displayName = state.user?.display_name || "Profile";
    const email = state.user?.email || (state.demo ? "Sample data" : "Account details");
    const initial = displayName.trim().slice(0, 1).toUpperCase() || "P";
    $("#sidebar-profile-name").textContent = displayName;
    $("#sidebar-profile-email").textContent = email;
    $("#avatar-settings").textContent = initial;
    $("#profile-avatar-large").textContent = initial;
    $("#profile-name").textContent = displayName;
    $("#profile-email").textContent = email;
    $("#profile-status").textContent = state.demo ? "Preview mode" : state.user?.id ? "Signed in" : "Workspace access";
    $("#sign-out-button").classList.toggle("hidden", state.demo);
  }
  function showProfile() {
    updateProfileUI();
    $("#profile-dialog").showModal();
  }
  function safeAboutUrl(value) {
    try {
      const url = new URL(value);
      return ["http:", "https:"].includes(url.protocol) ? url.href : "";
    } catch { return ""; }
  }
  async function showAbout() {
    try {
      const info = await api("/api/about");
      $("#about-app-name").textContent = info.app_name || "Budget Splitter";
      $("#about-tagline").textContent = info.tagline || "Good trips, clear tabs.";
      $("#about-description").textContent = info.description || "A calmer way to plan trips, track shared costs, and settle up together.";
      const founderName = String(info.founder_name || "").trim();
      const founderTitle = String(info.founder_title || "").trim();
      const founderBio = String(info.founder_bio || "").trim();
      $("#founder-card").classList.toggle("hidden", !founderName && !founderTitle && !founderBio);
      $("#founder-name").textContent = founderName;
      $("#founder-title").textContent = founderTitle;
      $("#founder-title").classList.toggle("hidden", !founderTitle);
      $("#founder-initial").textContent = founderName.slice(0, 1).toUpperCase() || "✦";
      const photo = $("#founder-photo");
      const photoLink = $("#founder-photo-link");
      const photoHint = $("#founder-photo-hint");
      photo.classList.add("hidden");
      photo.removeAttribute("src");
      photoLink.removeAttribute("href");
      photoLink.removeAttribute("aria-label");
      photoHint.classList.add("hidden");
      if (/^\/assets\/founder-photo\.(jpg|jpeg|png|webp)$/.test(info.founder_photo_url || "")) {
        photo.alt = `Portrait of ${founderName || "the founder"}`;
        photo.onload = () => {
          photo.classList.remove("hidden");
          photoLink.href = info.founder_photo_url;
          photoLink.setAttribute("aria-label", `View full photo of ${founderName || "the founder"} (opens in a new tab)`);
          photoHint.classList.remove("hidden");
        };
        photo.onerror = () => photo.classList.add("hidden");
        photo.src = info.founder_photo_url;
      }
      $("#founder-bio").textContent = founderBio;
      $("#founder-bio").classList.toggle("hidden", !founderBio);
      const story = founderName && Array.isArray(info.founder_story) ? info.founder_story : [];
      $("#founder-story-lines").replaceChildren(...story.map(line => {
        const item = document.createElement("li");
        item.textContent = String(line);
        return item;
      }));
      $("#founder-story").classList.toggle("hidden", !story.length);
      const links = [];
      const github = safeAboutUrl(info.github_url || "");
      if (github) links.push(`<a href="${escapeHtml(github)}" target="_blank" rel="noopener noreferrer"><span aria-hidden="true">↗</span> GitHub · ${escapeHtml(new URL(github).pathname.split("/").filter(Boolean).pop() || "Profile")}</a>`);
      const linkedin = safeAboutUrl(info.linkedin_url || "");
      if (linkedin) links.push(`<a href="${escapeHtml(linkedin)}" target="_blank" rel="noopener noreferrer"><span class="linkedin-mark" aria-hidden="true">in</span> LinkedIn</a>`);
      const email = String(info.contact_email || "").trim();
      if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) links.push(`<a href="mailto:${encodeURIComponent(email)}"><span aria-hidden="true">✉</span> ${escapeHtml(email)}</a>`);
      $("#about-links").innerHTML = links.join("");
      $("#about-links").classList.toggle("hidden", !links.length);
      $("#about-dialog").showModal();
    } catch (error) { showToast(error.message || "Could not load About details.", true); }
  }
  function showThemeDialog() {
    $("#theme-dialog").showModal();
  }
  async function signOut() {
    try {
      const response = await fetch(`${state.base}/api/auth/logout`, { method: "POST", headers: state.token ? { Authorization: `Bearer ${state.token}` } : {} });
      if (!response.ok && response.status !== 401) throw new Error("Sign out failed.");
    } catch {
      if (!window.BudgetNative) { showToast("Could not sign out. Check your connection and try again.", true); return; }
    }
    if (window.BudgetNative) window.BudgetNative.postMessage(JSON.stringify({ type: "clear-session" }));
    state.token = "";
    state.user = null;
    state.trips = [];
    sessionStorage.removeItem("budget_splitter_token");
    $("#profile-dialog").close();
    setAuthMode("login");
    showAuthPage();
  }
  function renderNotificationCount() {
    $("#notification-count").textContent = state.notifications.filter(item => !item.read_at).length;
  }
  async function showNotifications() {
    try {
      state.notifications = await api("/api/notifications");
      $("#notification-list").innerHTML = state.notifications.length ? state.notifications.map(item => `<div class="notification-row ${item.read_at ? "" : "unread"}"><div class="settlement-main"><strong>${escapeHtml(item.message)}</strong><span>${escapeHtml(new Date(item.created_at).toLocaleString())}</span></div>${!item.read_at ? `<button class="text-button" data-read-notification="${escapeHtml(item.id)}">Mark read</button>` : ""}</div>`).join("") : `<div class="empty-inline">You're all caught up.</div>`;
      $$('[data-read-notification]').forEach(button => button.addEventListener("click", async () => {
        await api(`/api/notifications/${encodeURIComponent(button.dataset.readNotification)}`, { method: "PATCH", body: "{}" });
        await showNotifications();
      }));
      renderNotificationCount(); $("#notifications-dialog").showModal();
    } catch (error) { showToast(error.message, true); }
  }
  async function acceptPendingInvite() {
    const token = sessionStorage.getItem("budget_splitter_pending_invite");
    if (!token || !state.user?.id || state.demo) return;
    const joined = await api("/api/invites/accept", { method: "POST", body: JSON.stringify({ token }) });
    sessionStorage.removeItem("budget_splitter_pending_invite");
    await loadDashboard(); await openTrip(joined.trip_id);
    showToast(`Joined ${state.trip?.name || "the trip"}.`);
  }
  function renderDashboard() {
    $("#claim-trip-button").classList.toggle("hidden", !state.user?.id);
    $("#metric-trips").textContent = state.trips.length;
    const totalExpenses = state.trips.reduce((count, trip) => count + (trip.expense_count || 0), 0);
    $("#metric-spend").textContent = totalExpenses;
    $("#metric-settle").textContent = state.dashboardSettlementCount ?? "—";
    $("#trip-grid").innerHTML = state.trips.map((trip, index) => {
      const spend = state.tripSummaries?.[trip.trip_id]?.total?.spent || "—";
      const people = trip.participants || [];
      return `<article class="trip-card trip-tone-${index % 6}" data-trip="${escapeHtml(trip.trip_id)}" data-trip-search="${escapeHtml(trip.name.toLowerCase())}" tabindex="0" role="button" aria-label="Open ${escapeHtml(trip.name)}">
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
    const tripSearch = $("#trip-search");
    if (tripSearch) {
      tripSearch.value = state.tripQuery || "";
      tripSearch.oninput = () => {
        state.tripQuery = tripSearch.value.toLowerCase().trim();
        $$(".trip-card").forEach(card => { card.hidden = !card.dataset.tripSearch.includes(state.tripQuery); });
      };
    }
  }
  async function loadDashboard() {
    const [dashboard, user, notifications] = await Promise.all([
      api("/api/trips?summary=1"), api("/api/auth/me").catch(() => null), api("/api/notifications").catch(() => []),
    ]);
    state.user = user;
    state.notifications = notifications;
    renderNotificationCount();
    state.trips = dashboard.trips;
    state.tripSummaries = dashboard.summaries;
    state.dashboardSettlementCount = dashboard.settlement_count;
    renderDashboard();
    setConnection(true);
    updateOfflineBanner();
    if (navigator.onLine) void syncOfflineExpenses();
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
      if (table) return `<div class="expense-row table-row" data-search="${escapeHtml(`${expense.description} ${expense.paid_by} ${categoryNames[expense.category] || expense.category}`.toLowerCase())}" data-category="${escapeHtml(expense.category)}">
        <div class="expense-main"><strong>${escapeHtml(expense.description)}</strong><span>${escapeHtml(expense.paid_by)} paid · ${escapeHtml(formatExpenseDate(expense.spent_on))}${expense.pending_approvals ? ` · ${expense.pending_approvals} approval${expense.pending_approvals === 1 ? "" : "s"} pending` : expense.flagged_approvals ? " · Flagged for review" : ""}</span></div>
        <div class="table-cell"><span class="table-category">${escapeHtml(categoryNames[expense.category] || expense.category)}</span></div>
        <div class="table-cell"><strong>${escapeHtml(expense.amount)}</strong><br><span>${expense.amount !== expense.amount_in_trip_currency ? escapeHtml(expense.amount_in_trip_currency) : ""}</span></div>
        <div class="row-actions expense-actions-cell">${expense.approval_required && state.user?.id && !expense.approvals?.some(item => item.author === state.user.display_name && item.status === "approved") ? `<button class="icon-button" data-approval-action="approved" data-id="${escapeHtml(expense.expense_id)}" aria-label="Approve expense">✓</button><button class="icon-button" data-approval-action="flagged" data-id="${escapeHtml(expense.expense_id)}" aria-label="Flag expense">!</button>` : ""}${expense.has_receipt ? `<button class="icon-button" data-action="receipt" data-id="${escapeHtml(expense.expense_id)}" aria-label="View receipt">▧</button>` : ""}<button class="icon-button" data-action="edit" data-id="${escapeHtml(expense.expense_id)}" aria-label="Edit expense">✎</button><button class="icon-button" data-action="delete" data-id="${escapeHtml(expense.expense_id)}" aria-label="Delete expense">×</button></div>
      </div>`;
      return `<div class="expense-row"><div class="expense-symbol">${({ food: "⌁", accommodation: "⌂", transport: "↗", activities: "◒", groceries: "♧", shopping: "◌", other: "·" })[expense.category] || "·"}</div>
        <div class="expense-main"><strong>${escapeHtml(expense.description)}</strong><span>${escapeHtml(expense.paid_by)} paid · ${escapeHtml(categoryNames[expense.category] || expense.category)} · ${escapeHtml(formatExpenseDate(expense.spent_on))}</span></div>
        <div class="expense-trailing">${escapeHtml(expense.amount_in_trip_currency)}<small>${expense.amount !== expense.amount_in_trip_currency ? escapeHtml(expense.amount) : ""}</small></div></div>`;
    }).join("");
  }
  function renderOverview() {
    const suggested = state.balances?.settlements || [];
    const recent = [...state.expenses].reverse().slice(0, 5);
    $("#tab-overview").innerHTML = `${renderSpendChart()}<div class="overview-grid">
      <article class="panel-card"><div class="panel-title-row"><h3>Where everyone stands</h3><span class="subtle-label">Net balances</span></div><div class="balance-list">${renderBalanceRows(state.balances?.balances)}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Suggested to settle</h3><button class="text-button" data-goto="settlements">View all</button></div><div class="settlement-list">${suggested.length ? suggested.map(item => `<div class="settlement-row"><div class="mini-avatar">${escapeHtml(item.from.slice(0, 1))}</div><div class="settlement-main"><strong>${escapeHtml(item.from)} <span style="color:#9aa39c;font-weight:400">pays</span> ${escapeHtml(item.to)}</strong><span>Suggested repayment</span></div><span class="settlement-chip">${escapeHtml(item.amount)}</span></div>`).join("") : `<div class="empty-inline">Everyone is settled up. Nice.</div>`}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Recent expenses</h3><button class="text-button" data-goto="expenses">View all</button></div><div class="expense-list">${renderExpenseRows(recent)}</div></article>
      <article class="panel-card"><div class="panel-title-row"><h3>Budget check-in</h3><button class="text-button" data-goto="budget">Manage</button></div>${budgetCompact(state.budget)}</article>
    </div>`;
  }
  function renderSpendChart() {
    const byDate = new Map();
    for (const expense of state.expenses) {
      const key = expense.spent_on || "Undated";
      byDate.set(key, (byDate.get(key) || 0) + amountValue(expense.amount_in_trip_currency));
    }
    const entries = [...byDate.entries()].sort(([a], [b]) => a.localeCompare(b)).slice(-7);
    const peak = Math.max(1, ...entries.map(([, value]) => value));
    return `<article class="panel-card spend-chart-card"><div class="panel-title-row"><div><h3>Spending rhythm</h3><span class="subtle-label">Daily spend · ${escapeHtml(state.trip.currency)}</span></div><span class="chart-total">${state.expenses.length} expense${state.expenses.length === 1 ? "" : "s"}</span></div>
      ${entries.length ? `<div class="spend-chart" role="img" aria-label="Daily trip spending bar chart">${entries.map(([day, value]) => `<div class="chart-column" title="${escapeHtml(formatDate(day))}: ${escapeHtml(state.trip.currency)} ${value.toLocaleString()}"><div class="chart-bar-wrap"><span class="chart-value">${escapeHtml(state.trip.currency)} ${value.toLocaleString()}</span><span class="chart-bar" style="height:${Math.max(7, value / peak * 100)}%"></span></div><span class="chart-label">${escapeHtml(formatDate(day) || day)}</span></div>`).join("")}</div>` : `<div class="empty-inline">Add expenses to see your spending pattern.</div>`}</article>`;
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
    const queued = state.user?.id ? pendingExpenses().filter(item => item.owner_id === state.user.id && item.trip_id === state.trip.trip_id) : [];
    $("#tab-expenses").innerHTML = `<article class="panel-card"><div class="panel-title-row"><div><h3>Expense ledger</h3><span class="subtle-label">${state.expenses.length} entries · amounts shown in their original currency</span></div><button class="button button-primary" data-add-expense>＋ Add expense</button></div>
      ${state.tripRole?.role === "owner" ? `<label class="approval-toggle"><input id="approval-required-toggle" type="checkbox" ${state.tripSettings.approval_required ? "checked" : ""}> Require every trip member to approve new expenses</label>` : ""}
      <div class="ledger-tools"><label class="search-box"><span>⌕</span><input id="expense-search" type="search" placeholder="Search expenses, people, categories" value="${escapeHtml(state.expenseQuery)}"></label><select id="expense-filter" aria-label="Filter by category"><option value="all">All categories</option>${categories.map(category => `<option value="${category}" ${state.expenseCategory === category ? "selected" : ""}>${escapeHtml(categoryNames[category])}</option>`).join("")}</select></div>
      ${queued.length ? `<div class="pending-sync"><strong>${queued.length} expense${queued.length === 1 ? "" : "s"} waiting to sync</strong><span>Saved on this device · syncs when the connection returns</span>${queued.map(item => `<div>${escapeHtml(item.body.description)} · ${escapeHtml(item.body.currency)} ${escapeHtml(item.body.amount)}</div>`).join("")}</div>` : ""}<div class="expense-table-head"><span>Expense</span><span>Category</span><span>Amount</span><span></span></div><div>${renderExpenseRows(state.expenses, true)}</div></article>`;
    const search = $("#expense-search");
    const categoryFilter = $("#expense-filter");
    const applyFilters = () => {
      state.expenseQuery = search.value.toLowerCase().trim();
      state.expenseCategory = categoryFilter.value;
      $$(".table-row[data-search]", $("#tab-expenses")).forEach(row => {
        row.hidden = !row.dataset.search.includes(state.expenseQuery) || (state.expenseCategory !== "all" && row.dataset.category !== state.expenseCategory);
      });
    };
    search.addEventListener("input", applyFilters);
    categoryFilter.addEventListener("change", applyFilters);
    $$("[data-action]", $("#tab-expenses")).forEach(button => button.addEventListener("click", event => {
      event.stopPropagation();
      const expense = state.expenses.find(item => item.expense_id === button.dataset.id);
      if (button.dataset.action === "edit") openExpenseDialog(expense);
      else if (button.dataset.action === "delete") deleteExpense(expense);
      else if (button.dataset.action === "receipt") openReceipt(expense);
    }));
    $$('[data-approval-action]', $("#tab-expenses")).forEach(button => button.addEventListener("click", async () => {
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/expenses/${encodeURIComponent(button.dataset.id)}/approval`, { method: "POST", body: JSON.stringify({ status: button.dataset.approvalAction }) }); await loadTripDetails(); showToast(button.dataset.approvalAction === "approved" ? "Expense approved." : "Expense flagged for review."); }
      catch (error) { showToast(error.message, true); }
    }));
    $("#approval-required-toggle")?.addEventListener("change", async event => {
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/settings`, { method: "PUT", body: JSON.stringify({ approval_required: event.target.checked }) }); await loadTripDetails(); showToast("Expense approval setting updated."); }
      catch (error) { event.target.checked = !event.target.checked; showToast(error.message, true); }
    });
  }
  function renderBudget() {
    const summary = state.budget || { total: { budget: null, spent: "", remaining: null, over_budget: false }, categories: {} };
    const categoryList = [...new Set([...categoriesListFromSummary(summary), ...categories])];
    $("#tab-budget").innerHTML = `<div class="overview-grid"><article class="panel-card"><div class="panel-title-row"><h3>Trip budget</h3><span class="subtle-label">${escapeHtml(summary.currency || state.trip.currency)}</span></div>
      ${budgetLineHtml("total", "Total trip budget", summary.total)}
      <form class="budget-form" data-budget-form><input type="hidden" name="category" value="total"><input name="amount" type="number" min="0.0001" step="any" placeholder="Set total budget" value="${summary.total?.budget ? amountValue(summary.total.budget) : ""}"><button class="button button-primary">Save</button></form>
      </article><article class="panel-card"><div class="panel-title-row"><h3>Category budgets</h3><span class="subtle-label">Track the things that add up</span></div>
        ${categoryList.map(category => `<div class="budget-category-row"><div class="budget-category-head"><span>${escapeHtml(categoryNames[category] || category)}</span><span>${escapeHtml(summary.categories?.[category]?.spent || `${summary.currency} 0.00`)}</span></div>
          ${budgetLineHtml(category, "", summary.categories?.[category])}
          <form class="budget-form" data-budget-form><input type="hidden" name="category" value="${escapeHtml(category)}"><input name="amount" type="number" min="0.0001" step="any" placeholder="Set ${escapeHtml(categoryNames[category] || category)} limit" value="${summary.categories?.[category]?.budget ? amountValue(summary.categories[category].budget) : ""}"><button class="button button-secondary">Save</button></form></div>`).join("")}
      </article></div>`;
    $$("[data-budget-form]").forEach(form => form.addEventListener("submit", saveBudget));
  }
  function categoriesListFromSummary(summary) { return Object.keys(summary.categories || {}); }
  function renderPlans() {
    const itinerary = state.itinerary || [];
    const budgets = state.personBudgets || {};
    $("#tab-plans").innerHTML = `<div class="overview-grid"><article class="panel-card"><div class="panel-title-row"><div><h3>Trip itinerary</h3><span class="subtle-label">Keep bookings and plans alongside trip expenses</span></div></div>
      <form id="itinerary-form" class="plan-form"><label>Plan or reservation<input name="title" required maxlength="120" placeholder="Museum tickets"></label><div class="form-grid"><label>Date and time<input name="starts_at" type="datetime-local"></label><label>Location<input name="location" maxlength="200" placeholder="Address or meeting point"></label><label>Booking reference<input name="booking_reference" maxlength="100"></label><label class="span-two">Notes<input name="notes" maxlength="2000" placeholder="Confirmation details"></label></div><button class="button button-primary">Add to itinerary</button></form>
      <div class="plan-list">${itinerary.length ? itinerary.map(item => `<div class="plan-row"><div class="mini-avatar">✈</div><div class="settlement-main"><strong>${escapeHtml(item.title)}</strong><span>${escapeHtml(item.starts_at ? new Date(item.starts_at).toLocaleString() : "Date not set")}${item.location ? ` · ${escapeHtml(item.location)}` : ""}</span>${item.booking_reference ? `<span>Booking ref: ${escapeHtml(item.booking_reference)}</span>` : ""}${item.notes ? `<span>${escapeHtml(item.notes)}</span>` : ""}</div><button class="icon-button" data-remove-plan="${escapeHtml(item.item_id)}" aria-label="Remove itinerary item">×</button></div>`).join("") : `<div class="empty-inline">Add your first activity or booking.</div>`}</div></article>
      <article class="panel-card"><div class="panel-title-row"><div><h3>Per-person budgets</h3><span class="subtle-label">Based on each person's recorded share</span></div></div>${state.trip.participants.map(person => { const item = budgets[person] || {}; return `<form class="person-budget-form" data-person-budget="${escapeHtml(person)}"><div class="settlement-main"><strong>${escapeHtml(person)}</strong><span>${escapeHtml(item.spent || `${state.trip.currency} 0.00`)} spent${item.over_budget ? " · Over budget" : ""}</span></div><input aria-label="${escapeHtml(person)} budget" name="amount" type="number" min="0.0001" step="any" placeholder="Set budget" value="${item.budget ? amountValue(item.budget) : ""}"><button class="button button-secondary">Save</button></form>`; }).join("")}</article>
      <article class="panel-card"><div class="panel-title-row"><div><h3>Recurring expenses</h3><span class="subtle-label">Due expenses are added automatically when a trip opens</span></div></div><form id="recurring-form" class="plan-form"><label>Description<input name="description" required placeholder="Weekly accommodation"></label><div class="form-grid"><label>Amount (${escapeHtml(state.trip.currency)})<input name="amount" required type="number" min="0.0001" step="any"></label><label>Paid by<select name="paid_by">${state.trip.participants.map(person => `<option>${escapeHtml(person)}</option>`).join("")}</select></label><label>Repeat every (days)<input name="interval_days" type="number" min="1" max="365" value="30" required></label><label>First date<input name="next_date" type="date" value="${new Date().toISOString().slice(0, 10)}" required></label><label>Category<select name="category">${categories.map(category => `<option value="${category}">${escapeHtml(categoryNames[category])}</option>`).join("")}</select></label></div><button class="button button-primary">Schedule expense</button></form><div class="plan-list">${state.recurring.length ? state.recurring.map(item => `<div class="plan-row"><div class="mini-avatar">↻</div><div class="settlement-main"><strong>${escapeHtml(item.description)} · ${escapeHtml(item.amount)}</strong><span>Every ${item.interval_days} days · next on ${escapeHtml(item.next_date)}</span></div><button class="icon-button" data-remove-recurring="${escapeHtml(item.recurring_id)}" aria-label="Remove recurring expense">×</button></div>`).join("") : `<div class="empty-inline">No recurring expenses scheduled.</div>`}</div></article></div>`;
    const form = $("#itinerary-form");
    form?.addEventListener("submit", async event => {
      event.preventDefault(); const body = Object.fromEntries(new FormData(form).entries());
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/itinerary`, { method: "POST", body: JSON.stringify(body) }); await loadTripDetails(); showToast("Added to the itinerary."); }
      catch (error) { showToast(error.message, true); }
    });
    $$("[data-remove-plan]").forEach(button => button.addEventListener("click", async () => {
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/itinerary/${encodeURIComponent(button.dataset.removePlan)}`, { method: "DELETE" }); await loadTripDetails(); }
      catch (error) { showToast(error.message, true); }
    }));
    $$("[data-person-budget]").forEach(form => form.addEventListener("submit", async event => {
      event.preventDefault();
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/person-budgets`, { method: "PUT", body: JSON.stringify({ participant_name: form.dataset.personBudget, amount: form.elements.amount.value }) }); await loadTripDetails(); showToast("Personal budget updated."); }
      catch (error) { showToast(error.message, true); }
    }));
    $("#recurring-form")?.addEventListener("submit", async event => {
      event.preventDefault(); const body = Object.fromEntries(new FormData(event.currentTarget).entries()); body.split_among = state.trip.participants;
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/recurring`, { method: "POST", body: JSON.stringify(body) }); await loadTripDetails(); showToast("Recurring expense scheduled."); }
      catch (error) { showToast(error.message, true); }
    });
    $$("[data-remove-recurring]").forEach(button => button.addEventListener("click", async () => {
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/recurring/${encodeURIComponent(button.dataset.removeRecurring)}`, { method: "DELETE" }); await loadTripDetails(); }
      catch (error) { showToast(error.message, true); }
    }));
  }
  function renderActivity() {
    $("#tab-activity").innerHTML = `<div class="overview-grid"><article class="panel-card"><div class="panel-title-row"><div><h3>Trip chat</h3><span class="subtle-label">Questions and notes for the group</span></div></div>${state.user?.id ? `<form id="comment-form" class="comment-form"><textarea name="body" required maxlength="2000" placeholder="Ask about an expense or leave a note"></textarea><button class="button button-primary">Post comment</button></form>` : `<div class="empty-inline">Sign in with a trip account to post comments.</div>`}<div class="comment-list">${state.comments.length ? state.comments.map(comment => `<div class="comment-row"><div class="mini-avatar">${escapeHtml(comment.author.slice(0, 1).toUpperCase())}</div><div class="settlement-main"><strong>${escapeHtml(comment.author)}</strong><span>${escapeHtml(new Date(comment.created_at).toLocaleString())}</span><p>${escapeHtml(comment.body)}</p></div></div>`).join("") : `<div class="empty-inline">Start the conversation for this trip.</div>`}</div></article><article class="panel-card"><div class="panel-title-row"><div><h3>Activity history</h3><span class="subtle-label">Recent changes in this trip</span></div></div><div class="plan-list">${state.activity.length ? state.activity.map(item => `<div class="plan-row"><div class="mini-avatar">↻</div><div class="settlement-main"><strong>${escapeHtml(item.actor_name)} · ${escapeHtml(item.action)}</strong><span>${escapeHtml(new Date(item.created_at).toLocaleString())}</span></div></div>`).join("") : `<div class="empty-inline">Trip changes will appear here.</div>`}</div></article></div>`;
    $("#comment-form")?.addEventListener("submit", async event => {
      event.preventDefault(); const form = event.currentTarget;
      try { await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/comments`, { method: "POST", body: JSON.stringify({ body: form.elements.body.value }) }); await loadTripDetails(); showToast("Comment posted."); }
      catch (error) { showToast(error.message, true); }
    });
  }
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
    const contactsByName = Object.fromEntries(state.contacts.map(contact => [contact.name, contact]));
    const canSendSummary = state.tripRole?.role === "owner";
    const friendRows = state.trip.participants.map(person => {
      const currency = localStorage.getItem(currencyPreferenceKey(person)) || state.trip.currency;
      const contact = contactsByName[person] || {};
      const hasContact = Boolean(contact.email || contact.phone);
      return `<div class="currency-share-row" data-share-person="${escapeHtml(person)}"><div class="member-summary-header"><div class="currency-share-person"><span class="mini-avatar">${escapeHtml(person.slice(0, 1).toUpperCase())}</span><strong>${escapeHtml(person)}</strong></div>${canSendSummary ? `<button type="button" class="button button-primary member-summary-send" data-send-member="${escapeHtml(person)}" aria-label="Send trip settlement summary to ${escapeHtml(person)}" ${hasContact ? "" : "disabled title=\"Save an email or phone number first\""}><span aria-hidden="true">✉</span> Send summary</button>` : ""}</div><label>Receives in<select data-share-currency>${currencySelectOptions(currency)}</select></label><label>Rate · 1 ${escapeHtml(state.trip.currency)} =<input data-share-rate type="number" min="0.00000001" step="any" value="1" aria-label="Exchange rate for ${escapeHtml(person)}"></label><span class="currency-share-value" data-share-value>—</span><div class="currency-share-actions"><button class="button button-secondary" data-fetch-rate>Get rate</button><button class="button button-primary" data-copy-share>Copy summary</button></div><small class="currency-share-note" data-share-note>Choose a currency and get a reference rate. You can edit it manually.</small>${canSendSummary ? `<form class="contact-form" data-contact-person="${escapeHtml(person)}"><label>Email<input type="email" name="email" maxlength="254" value="${escapeHtml(contact.email || "")}" placeholder="friend@example.com"></label><label>Mobile · international format<input type="tel" name="phone" value="${escapeHtml(contact.phone || "")}" placeholder="+<country code><number>" autocomplete="tel"></label><button class="button button-secondary">Save contact</button></form>` : ""}</div>`;
    }).join("");
    $("#tab-settlements").innerHTML = `<article class="panel-card"><div class="panel-title-row"><div><h3>Record a repayment</h3><span class="subtle-label">Payments are reflected in everyone's updated balance</span></div></div>
      ${debtors.length && creditors.length ? `<form class="settlement-form" id="settlement-form"><label>Paid by<select name="paid_by">${debtors.map(name => `<option>${escapeHtml(name)}</option>`).join("")}</select></label><label>Paid to<select name="paid_to">${creditors.map(name => `<option>${escapeHtml(name)}</option>`).join("")}</select></label><label>Amount (${escapeHtml(state.trip.currency)})<input name="amount" required type="number" min="0.0001" step="any" placeholder="0.00"></label><button class="button button-primary">Record payment</button></form>` : `<div class="empty-inline">No payments are due right now.</div>`}
      <div class="panel-title-row" style="margin-top:14px"><h3>Suggested transfers</h3><span class="subtle-label">${suggested.length} remaining</span></div>
      <div class="settlement-list">${suggested.length ? suggested.map(item => `<div class="settlement-row"><div class="mini-avatar">${escapeHtml(item.from.slice(0, 1))}</div><div class="settlement-main"><strong>${escapeHtml(item.from)} pays ${escapeHtml(item.to)}</strong><span>Based on current shared expenses</span></div><span class="settlement-chip">${escapeHtml(item.amount)}</span></div>`).join("") : `<div class="empty-inline">All settled up.</div>`}</div>
      <div class="currency-share-panel"><div class="panel-title-row"><div><h3>Send each friend their total</h3><span class="subtle-label">Convert the trip summary into each person's currency</span></div></div><p class="currency-share-intro">Pick a currency for every friend, fetch an indicative exchange rate, then copy their personal summary. Rates can be adjusted to match the amount charged by your bank.</p><div class="currency-share-list">${friendRows}</div><small class="fx-disclaimer">Reference rates only. Confirm the final amount with your payment provider.</small></div>
      <div class="currency-share-panel"><div class="panel-title-row"><div><h3>Final trip settlement</h3><span class="subtle-label">Send a personal summary to one member or notify the whole group</span></div>${canSendSummary ? `<button class="button button-primary settlement-send-all" id="send-final-settlement">Send to all</button>` : ""}</div><p class="currency-share-intro">Each member receives their personal amount to pay or receive plus the full suggested transfer list.</p><div class="delivery-readiness"><span>Email: <strong>${state.deliveryStatus.email_configured ? "Configured" : "Needs SMTP setup"}</strong></span><span>SMS: <strong>${state.deliveryStatus.sms_configured ? "Configured" : "Needs Twilio setup"}</strong></span></div></div>
      <div class="panel-title-row" style="margin-top:24px"><h3>Payment history</h3></div><div class="settlement-list">${state.settlements.length ? state.settlements.map(payment => `<div class="settlement-row"><div class="mini-avatar">✓</div><div class="settlement-main"><strong>${escapeHtml(payment.paid_by)} paid ${escapeHtml(payment.paid_to)}</strong><span>${escapeHtml(payment.note || "Repayment")} · ${escapeHtml(formatDate(payment.created_at?.slice(0, 10)))}</span></div><span class="settlement-chip">${escapeHtml(payment.amount)}</span></div>`).join("") : `<div class="empty-inline">Recorded repayments will appear here.</div>`}</div></article>`;
    const form = $("#settlement-form");
    if (form) form.addEventListener("submit", submitSettlement);
    $$('[data-contact-person]', $("#tab-settlements")).forEach(contactForm => contactForm.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        const values = Object.fromEntries(new FormData(contactForm));
        await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/contacts`, { method: "PUT", body: JSON.stringify({ participant_name: contactForm.dataset.contactPerson, ...values }) });
        state.contacts = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/contacts`);
        renderSettlements(); showToast("Settlement contact saved.");
      } catch (error) { showToast(error.message); }
    }));
    const sendSummary = async (button, participantName = "") => {
      const targetLabel = participantName || "all trip members";
      if (!confirm(`Send the final settlement summary to ${targetLabel}${participantName ? "" : " now"}?`)) return;
      const originalMarkup = button.innerHTML;
      button.disabled = true;
      button.textContent = "Sending…";
      try {
        const result = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/final-settlement`, { method: "POST", body: JSON.stringify(participantName ? { participant_name: participantName } : {}) });
        const failed = result.members.filter(member => !member.sent_via.length);
        if (participantName) {
          const member = result.members[0];
          if (member?.sent_via.length) showToast(`Settlement summary sent to ${participantName} via ${member.sent_via.join(" and ")}.`);
          else { showToast(`Could not send ${participantName}'s summary.`, true); if (member?.errors.length) alert(member.errors.join("\n")); }
        } else {
          showToast(failed.length ? `Delivered to ${result.delivered} of ${result.total}; check provider setup or contact details.` : `Final settlement sent to all ${result.total} members.`);
          if (failed.length) alert(failed.map(member => `${member.participant}: ${member.errors.join("; ")}`).join("\n"));
        }
      } catch (error) { showToast(error.message); }
      finally { button.disabled = false; button.innerHTML = originalMarkup; }
    };
    const sendFinal = $("#send-final-settlement");
    if (sendFinal) sendFinal.addEventListener("click", () => sendSummary(sendFinal));
    $$('[data-send-member]', $("#tab-settlements")).forEach(button => button.addEventListener("click", () => sendSummary(button, button.dataset.sendMember)));
    $$('[data-share-person]', $("#tab-settlements")).forEach(row => {
      const person = row.dataset.sharePerson;
      const select = $("[data-share-currency]", row);
      const rateInput = $("[data-share-rate]", row);
      select.addEventListener("change", () => {
        localStorage.setItem(currencyPreferenceKey(person), select.value);
        rateInput.value = select.value === state.trip.currency ? "1" : "";
        $("[data-share-note]", row).textContent = select.value === state.trip.currency ? "Same as trip currency." : "Get a reference rate or enter one manually.";
        updateFriendShare(row);
      });
      rateInput.addEventListener("input", () => updateFriendShare(row));
      $("[data-fetch-rate]", row).addEventListener("click", () => fetchFriendRate(row));
      $("[data-copy-share]", row).addEventListener("click", () => copyFriendShare(row));
      if (select.value === state.trip.currency) rateInput.value = "1";
      updateFriendShare(row);
    });
  }
  function friendShareMessage(row) {
    const person = row.dataset.sharePerson;
    const quote = $("[data-share-currency]", row).value;
    const rate = Number($("[data-share-rate]", row).value);
    if (!Number.isFinite(rate) || rate <= 0) return null;
    const total = amountValue(state.budget?.total?.spent || "");
    const balance = amountValue(state.balances?.balances?.[person] || "");
    const transfers = (state.balances?.settlements || []).filter(item => item.from === person || item.to === person);
    const fmt = value => `${quote} ${formatCurrencyValue(value * rate, quote)}`;
    const balanceText = balance > 0.005 ? `You are owed ${fmt(balance)}.` : balance < -0.005 ? `Your share to pay is ${fmt(Math.abs(balance))}.` : "Your balance is settled.";
    const transferText = transfers.length ? transfers.map(item => `${item.from} pays ${item.to}: ${fmt(amountValue(item.amount))}`).join("\n") : "No payment is due right now.";
    return `Trip summary · ${state.trip.name}\nTotal group spend: ${fmt(total)} (converted from ${state.trip.currency} ${formatCurrencyValue(total, state.trip.currency)})\n${person}: ${balanceText}\nSuggested transfers:\n${transferText}\nRate used: 1 ${state.trip.currency} = ${rate} ${quote}`;
  }
  function updateFriendShare(row) {
    const message = friendShareMessage(row);
    const rate = Number($("[data-share-rate]", row).value);
    const quote = $("[data-share-currency]", row).value;
    const person = row.dataset.sharePerson;
    const balance = amountValue(state.balances?.balances?.[person] || "");
    const amount = Number.isFinite(rate) && rate > 0 ? `${quote} ${formatCurrencyValue(Math.abs(balance) * rate, quote)} ${balance > 0 ? "owed to them" : balance < 0 ? "to pay" : "settled"}` : "Add a valid rate";
    $("[data-share-value]", row).textContent = amount;
    $("[data-copy-share]", row).disabled = !message;
  }
  async function fetchFriendRate(row) {
    const base = state.trip.currency.toLowerCase();
    const quote = $("[data-share-currency]", row).value.toLowerCase();
    const note = $("[data-share-note]", row);
    if (base === quote) {
      $("[data-share-rate]", row).value = "1";
      note.textContent = "Same as trip currency. Rate: 1.";
      updateFriendShare(row); return;
    }
    const button = $("[data-fetch-rate]", row);
    button.disabled = true; note.textContent = "Fetching the latest reference rate…";
    try {
      const response = await fetch(`https://api.frankfurter.dev/v2/rate/${encodeURIComponent(base)}/${encodeURIComponent(quote)}`);
      const data = await response.json();
      if (!response.ok || !Number.isFinite(Number(data.rate))) throw new Error(data.message || "Rate unavailable for this currency pair.");
      $("[data-share-rate]", row).value = String(data.rate);
      note.textContent = `Reference rate dated ${data.date}: 1 ${base.toUpperCase()} = ${data.rate} ${quote.toUpperCase()}.`;
      updateFriendShare(row);
    } catch (error) {
      note.textContent = `${error.message} Enter the rate manually to continue.`;
    } finally { button.disabled = false; }
  }
  async function copyFriendShare(row) {
    const message = friendShareMessage(row);
    if (!message) return;
    try {
      await navigator.clipboard.writeText(message);
      showToast(`Summary copied for ${row.dataset.sharePerson}.`);
    } catch {
      const helper = document.createElement("textarea"); helper.value = message; helper.style.position = "fixed"; helper.style.opacity = "0";
      document.body.append(helper); helper.select();
      const copied = document.execCommand("copy"); helper.remove();
      showToast(copied ? `Summary copied for ${row.dataset.sharePerson}.` : "Could not copy summary. Select and copy manually.", !copied);
    }
  }
  function renderTab() {
    $$(".tab").forEach(tab => tab.classList.toggle("active", tab.dataset.tab === state.tab));
    $$(".tab-panel").forEach(panel => panel.classList.toggle("hidden", panel.id !== `tab-${state.tab}`));
    if (state.tab === "overview") renderOverview();
    if (state.tab === "expenses") renderExpenses();
    if (state.tab === "budget") renderBudget();
    if (state.tab === "settlements") renderSettlements();
    if (state.tab === "plans") renderPlans();
    if (state.tab === "activity") renderActivity();
    if (state.demo) {
      const panel = $(`#tab-${state.tab}`);
      if (panel) $$(`form button, form input, form select, [data-add-expense]`, panel).forEach(control => { control.disabled = true; });
    }
  }
  async function loadTripTab(id, tab, role) {
    const resources = {
      expenses: [["tripSettings", "settings"]],
      settlements: [["settlements", "settlements"], ["deliveryStatus", "delivery-status"],
        ...(role === "owner" ? [["contacts", "contacts"]] : [])],
      plans: [["itinerary", "itinerary"], ["personBudgets", "person-budgets"], ["recurring", "recurring"]],
      activity: [["comments", "comments"], ["activity", "activity"]],
    }[tab] || [];
    const values = await Promise.all(resources.map(([, path]) => api(`/api/trips/${id}/${path}`)));
    if (state.trip && encodeURIComponent(state.trip.trip_id) === id && state.tab === tab) {
      resources.forEach(([key], index) => { state[key] = values[index]; });
    }
  }
  async function selectTripTab(tab) {
    if (!state.trip) return;
    state.tab = tab;
    const id = encodeURIComponent(state.trip.trip_id);
    const panel = $("#tab-" + tab);
    $$(".tab").forEach(item => item.classList.toggle("active", item.dataset.tab === tab));
    $$(".tab-panel").forEach(item => item.classList.toggle("hidden", item !== panel));
    if (panel) panel.textContent = "Loading…";
    try {
      await loadTripTab(id, tab, state.tripRole?.role);
      if (state.trip && encodeURIComponent(state.trip.trip_id) === id && state.tab === tab) renderTab();
    } catch (error) {
      if (state.trip && encodeURIComponent(state.trip.trip_id) === id && state.tab === tab) {
        showTripLoadError(panel, error, () => selectTripTab(tab));
      }
    }
  }
  function showTripLoadError(panel, error, retry) {
    if (!panel) return;
    panel.replaceChildren();
    const message = document.createElement("p");
    message.textContent = error.message || "Could not load this trip.";
    const button = document.createElement("button");
    button.className = "button button-secondary";
    button.textContent = "Try again";
    button.addEventListener("click", retry);
    panel.append(message, button);
  }
  async function loadTripDetails() {
    if (!state.trip) return;
    const id = encodeURIComponent(state.trip.trip_id);
    const workspace = await api(`/api/trips/${id}/workspace`);
    if (!state.trip || encodeURIComponent(state.trip.trip_id) !== id) return;
    state.tripRole = { role: workspace.role };
    [state.expenses, state.balances, state.budget] = [workspace.expenses, workspace.balances, workspace.budget];
    try { await loadTripTab(id, state.tab, workspace.role); }
    catch (error) {
      showTripLoadError($("#tab-" + state.tab), error, () => selectTripTab(state.tab));
      throw error;
    }
    if (!state.trip || encodeURIComponent(state.trip.trip_id) !== id) return;
    $("#expense-count").textContent = state.expenses.length;
    $("#trip-name-heading").textContent = state.trip.name;
    $("#trip-meta").textContent = `${state.trip.participants.join(" · ")}  ·  ${state.trip.currency} reporting currency`;
    ["#invite-friend-button", "#backup-button", "#restore-button", "#transfer-ownership-button"].forEach(selector => $(selector).classList.toggle("hidden", state.tripRole?.role !== "owner"));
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
    $("#crumb-current").title = state.trip.name;
    try { await loadTripDetails(); }
    catch (error) {
      showTripLoadError($("#tab-overview"), error, () => openTrip(tripId));
      showToast(error.message, true);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  async function returnDashboard() {
    state.trip = null;
    $("#trip-view").classList.add("hidden");
    $("#dashboard-view").classList.remove("hidden");
    $("#crumb-current").textContent = "My trips";
    $("#crumb-current").removeAttribute("title");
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
  function showTripDialog() {
    $("#trip-error").textContent = "";
    $("#trip-form").reset();
    $("#trip-currency-input").value = "USD";
    $("#trip-member-count").value = "2";
    $("#trip-step-details").classList.remove("hidden");
    $("#trip-step-members").classList.add("hidden");
    $("#trip-step-kicker").textContent = "TRIP DETAILS · STEP 1 OF 2";
    $("#trip-step-title").textContent = "Plan your trip";
    $("#trip-step-copy").textContent = "Start with the basics. You can add more people later.";
    $("#trip-people-count-hint").textContent = state.user?.display_name ? "including you" : "total group size";
    $("#trip-member-count").value = state.user?.display_name ? "2" : "2";
    $("#trip-dialog").showModal();
  }
  function renderTripMemberContacts() {
    const host = $("#trip-member-contacts");
    const prior = $$("[data-trip-member-index]", host).map(row => ({
      name: $("[name=participant_name]", row).value,
      email: $("[name=email]", row).value,
      phone: $("[name=phone]", row).value,
    }));
    const count = Number.parseInt($("#trip-member-count").value, 10);
    if (!Number.isInteger(count) || count < 1 || count > 50) { host.innerHTML = ""; return; }
    $("#trip-members-heading").textContent = `${count} ${count === 1 ? "person" : "people"} in this trip`;
    host.innerHTML = Array.from({ length: count }, (_, index) => {
      const isOwner = Boolean(state.user?.display_name) && index === 0;
      const name = isOwner ? state.user.display_name : (prior[index]?.name || "");
      const email = isOwner ? state.user.email || prior[index]?.email || "" : prior[index]?.email || "";
      const phone = prior[index]?.phone || "";
      return `<div class="trip-member-contact" data-trip-member-index="${index}"><div class="trip-member-card-title"><span class="trip-member-number">${index + 1}</span><strong>${isOwner ? "You · trip organizer" : `Person ${index + 1}`}</strong></div><label>Name<input name="participant_name" type="text" required maxlength="80" value="${escapeHtml(name)}" placeholder="Full name" ${isOwner ? "readonly" : ""}></label><label>Email<input name="email" type="email" maxlength="254" value="${escapeHtml(email)}" placeholder="friend@example.com"></label><label>Phone<input name="phone" type="tel" value="${escapeHtml(phone)}" placeholder="+<country code><number>" autocomplete="tel"></label><small>Enter an email or a phone number in international format, with + or 00 followed by its country calling code. Spaces and common punctuation are accepted.</small></div>`;
    }).join("");
  }
  function showTripMembersStep() {
    const count = Number.parseInt($("#trip-member-count").value, 10);
    if (!$("#trip-name-input").reportValidity()) return;
    if (!Number.isInteger(count) || count < 1 || count > 50) {
      $("#trip-error").textContent = "Choose between 1 and 50 people.";
      return;
    }
    $("#trip-error").textContent = "";
    renderTripMemberContacts();
    $("#trip-step-details").classList.add("hidden");
    $("#trip-step-members").classList.remove("hidden");
    $("#trip-step-kicker").textContent = "MEMBER DETAILS · STEP 2 OF 2";
    $("#trip-step-title").textContent = "Who's coming along?";
    $("#trip-step-copy").textContent = "Add a name and at least one way to reach each person.";
  }
  function showTripDetailsStep() {
    $("#trip-error").textContent = "";
    $("#trip-step-members").classList.add("hidden");
    $("#trip-step-details").classList.remove("hidden");
    $("#trip-step-kicker").textContent = "TRIP DETAILS · STEP 1 OF 2";
    $("#trip-step-title").textContent = "Plan your trip";
    $("#trip-step-copy").textContent = "Start with the basics. You can add more people later.";
  }
  function showInviteDialog() {
    $("#invite-error").textContent = ""; $("#invite-url-wrap").classList.add("hidden"); $("#copy-invite-button").classList.add("hidden");
    $("#invite-participant").innerHTML = state.trip.participants.filter(person => person !== state.user?.display_name).map(person => `<option>${escapeHtml(person)}</option>`).join("");
    $("#invite-dialog").showModal();
  }
  async function createInvite(event) {
    if (event.submitter?.value === "cancel") return;
    event.preventDefault();
    const button = $("#create-invite-button"); button.disabled = true;
    try {
      const result = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/invites`, { method: "POST", body: JSON.stringify({ participant_name: $("#invite-participant").value, role: $("#invite-role").value, email: $("#invite-email").value.trim() }) });
      $("#invite-url").value = result.invite_url; $("#invite-url-wrap").classList.remove("hidden"); $("#copy-invite-button").classList.remove("hidden");
      $("#copy-invite-button").onclick = async () => { await navigator.clipboard.writeText(result.invite_url); showToast("Invite link copied."); };
      showToast("Invite link created. It expires in seven days.");
    } catch (error) { $("#invite-error").textContent = error.message; }
    finally { button.disabled = false; }
  }
  function showExpenseDialog() {
    state.editing = null;
    openExpenseDialog(null);
  }
  function openExpenseDialog(expense) {
    closeExpenseCalendar();
    state.editing = expense || null;
    const editing = Boolean(expense);
    $("#expense-error").textContent = "";
    $("#expense-dialog-title").textContent = editing ? "Edit expense" : "Add an expense";
    $("#save-expense-submit").innerHTML = editing ? "Save changes <span>→</span>" : "Save expense <span>→</span>";
    $("#expense-description").value = expense?.description || "";
    $("#expense-amount").value = expense ? String(amountValue(expense.amount)) : "";
    $("#expense-currency").value = expense?.amount?.slice(0, 3) || state.trip.currency;
    $("#expense-payer").innerHTML = state.trip.participants.map(person => `<option value="${escapeHtml(person)}" ${expense?.paid_by === person ? "selected" : ""}>${escapeHtml(person)}</option>`).join("");
    $("#expense-category").value = expense?.category || "food";
    $("#expense-date").value = expense?.spent_on || localDateValue();
    updateExpenseDateDay();
    const splitNames = expense ? Object.keys(expense.split) : state.trip.participants;
    const shareValues = Object.values(expense?.split || {}).map(amountValue);
    const isUnequal = shareValues.length > 1 && Math.max(...shareValues) - Math.min(...shareValues) > 1 / 10 ** currencyDigits(expense?.amount?.slice(0, 3) || state.trip.currency) + 1e-8;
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
    const splitMode = $("#split-mode").value;
    const custom = splitMode !== "equal";
    const unit = splitMode === "percent" ? "%" : splitMode === "weights" ? "weight" : "amount";
    const existingNames = existingShares ? Object.keys(existingShares) : state.trip.participants;
    $("#split-people").innerHTML = state.trip.participants.map(person => {
      const selected = existingNames.some(name => name.toLowerCase() === person.toLowerCase());
      const shareValue = existingShares?.[person] ? String(amountValue(existingShares[person])) : "";
      return `<label class="split-person"><input type="checkbox" data-person="${escapeHtml(person)}" ${selected ? "checked" : ""}><span>${escapeHtml(person)}</span>${custom ? `<input type="number" data-share="${escapeHtml(person)}" min="0" step="any" placeholder="${unit}" value="${splitMode === "custom" ? shareValue : ""}" aria-label="${escapeHtml(person)} ${unit}">` : ""}</label>`;
    }).join("");
  }
  function updateExchangeRate(existingRate) {
    const foreign = $("#expense-currency").value.trim().toUpperCase() !== state.trip.currency;
    $("#exchange-rate-wrap").classList.toggle("hidden", !foreign);
    $("#expense-rate").required = foreign;
    $("#expense-rate").value = foreign ? (existingRate || "") : "1";
  }
  async function lookupHistoricalExpenseRate() {
    const source = $("#expense-currency").value.toLowerCase();
    const target = state.trip.currency.toLowerCase();
    const spentOn = $("#expense-date").value;
    if (source === target) { $("#expense-rate").value = "1"; return; }
    if (!spentOn) { $("#expense-error").textContent = "Choose the expense date first."; return; }
    const button = $("#lookup-expense-rate"); button.disabled = true;
    try {
      const response = await fetch(`https://api.frankfurter.dev/v2/rate/${encodeURIComponent(source)}/${encodeURIComponent(target)}?date=${encodeURIComponent(spentOn)}`);
      const data = await response.json();
      if (!response.ok || !Number.isFinite(Number(data.rate))) throw new Error(data.message || "Historical rate is unavailable. Enter a rate manually.");
      $("#expense-rate").value = String(data.rate);
      $("#expense-error").textContent = `Reference rate for ${data.date}: 1 ${source.toUpperCase()} = ${data.rate} ${target.toUpperCase()}.`;
    } catch (error) { $("#expense-error").textContent = error.message; }
    finally { button.disabled = false; }
  }
  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = () => reject(new Error("Could not read the receipt image."));
      reader.readAsDataURL(file);
    });
  }
  async function scanReceiptText() {
    const file = $("#expense-receipt").files[0];
    if (!file) { $("#expense-error").textContent = "Choose a receipt image first."; return; }
    const button = $("#scan-receipt"); button.disabled = true; button.textContent = "Reading receipt…";
    try {
      if (!window.Tesseract) {
        await new Promise((resolve, reject) => {
          const script = document.createElement("script"); script.src = "https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js";
          script.onload = resolve; script.onerror = () => reject(new Error("Receipt scanner could not load. Check your internet connection.")); document.head.append(script);
        });
      }
      const worker = await window.Tesseract.createWorker("eng");
      try {
        const result = await worker.recognize(file);
        const text = result.data.text || "";
        const total = text.match(/(?:grand\s+total|amount\s+due|balance\s+due|total)[^\d]{0,20}(\d{1,3}(?:,\d{3})*(?:\.\d{2})|\d+\.\d{2})/i);
        if (total) $("#expense-amount").value = total[1].replaceAll(",", "");
        const firstLine = text.split(/\r?\n/).map(line => line.trim()).find(line => line.length >= 3 && line.length <= 80 && !/^(tax invoice|receipt|invoice|date|total)/i.test(line));
        if (firstLine && !$("#expense-description").value.trim()) $("#expense-description").value = firstLine;
        const dateMatch = text.match(/\b(20\d{2})[./-](\d{1,2})[./-](\d{1,2})\b/) || text.match(/\b(\d{1,2})[./-](\d{1,2})[./-](20\d{2})\b/);
        if (dateMatch) {
          const iso = dateMatch[1].length === 4 ? `${dateMatch[1]}-${dateMatch[2].padStart(2, "0")}-${dateMatch[3].padStart(2, "0")}` : `${dateMatch[3]}-${dateMatch[2].padStart(2, "0")}-${dateMatch[1].padStart(2, "0")}`;
          if (!Number.isNaN(Date.parse(iso))) {
            $("#expense-date").value = iso;
            updateExpenseDateDay();
          }
        }
        showToast(total ? "Receipt scanned. Check the amount and details before saving." : "Receipt text scanned. Please check and enter the total.");
      } finally { await worker.terminate(); }
    } catch (error) { $("#expense-error").textContent = error.message || "Could not read the receipt. Enter details manually."; }
    finally { button.disabled = false; button.textContent = "Scan receipt to fill details"; }
  }
  async function saveExpense(event) {
    if (event.submitter?.value === "cancel") return;
    event.preventDefault();
    const submit = $("#save-expense-submit");
    submit.disabled = true;
    $("#expense-error").textContent = "";
    let queuedBody = null;
    try {
      if (!formatExpenseDate($("#expense-date").value)) throw new Error("Choose a valid expense date.");
      const selected = $$("#split-people [data-person]").filter(input => input.checked).map(input => input.dataset.person);
      if (!selected.length) throw new Error("Choose at least one person to split this expense.");
      const body = {
        description: $("#expense-description").value.trim(), amount: $("#expense-amount").value,
        currency: $("#expense-currency").value.trim().toUpperCase(), paid_by: $("#expense-payer").value,
        category: $("#expense-category").value, spent_on: $("#expense-date").value,
        exchange_rate_to_trip: $("#expense-currency").value.trim().toUpperCase() === state.trip.currency ? "1" : $("#expense-rate").value,
      };
      if (!state.editing) body.client_request_id = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
      if (!state.editing) {
        const duplicate = state.expenses.find(item => item.description.trim().toLowerCase() === body.description.toLowerCase()
          && amountValue(item.amount) === Number(body.amount) && item.amount.slice(0, 3) === body.currency
          && item.paid_by === body.paid_by && item.spent_on === body.spent_on);
        if (duplicate && !confirm("A similar expense already exists for this person and date. Add this one anyway?")) return;
      }
      const splitMode = $("#split-mode").value;
      if (splitMode === "custom") {
        const shares = {};
        $$("#split-people [data-share]").forEach(input => { if (selected.includes(input.dataset.share) && input.value && Number(input.value) > 0) shares[input.dataset.share] = input.value; });
        body.shares = shares;
      } else if (splitMode === "percent" || splitMode === "weights") {
        const inputValues = $$("#split-people [data-share]").filter(input => selected.includes(input.dataset.share)).map(input => [input.dataset.share, Number(input.value)]);
        if (inputValues.some(([, value]) => !Number.isFinite(value) || value < 0)) throw new Error("Enter a valid non-negative share for each selected person.");
        const sum = inputValues.reduce((total, [, value]) => total + value, 0);
        if (sum <= 0 || (splitMode === "percent" && Math.abs(sum - 100) > 0.001)) throw new Error(splitMode === "percent" ? "Selected percentages must add up to 100%." : "Enter a positive weight for at least one person.");
        const digits = currencyDigits(body.currency);
        const scale = 10 ** digits;
        const totalMinor = Math.round(Number(body.amount) * scale);
        const shares = {};
        const portions = inputValues.map(([person, value]) => {
          const exact = totalMinor * value / sum;
          return { person, minor: Math.floor(exact), remainder: exact - Math.floor(exact) };
        });
        let centsLeft = totalMinor - portions.reduce((assigned, item) => assigned + item.minor, 0);
        [...portions].sort((a, b) => b.remainder - a.remainder).forEach(item => { if (centsLeft-- > 0) item.minor += 1; });
        portions.forEach(({ person, minor }) => { if (minor > 0) shares[person] = (minor / scale).toFixed(digits); });
        body.shares = shares;
      } else body.split_among = selected;
      queuedBody = body;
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
    } catch (error) {
      if (!state.editing && queuedBody && (error instanceof TypeError || !navigator.onLine)) {
        try {
          if (queuedBody.receipt_base64?.length > 3_500_000) throw new Error("This receipt is too large to keep in the offline queue. Try again when connected.");
          if (!state.user?.id) throw new Error("Sign in before saving an offline expense.");
          const queue = pendingExpenses(); queue.push({ queue_id: crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`, owner_id: state.user.id, trip_id: state.trip.trip_id, body: queuedBody, queued_at: new Date().toISOString() });
          localStorage.setItem(outboxKey, JSON.stringify(queue)); updateOfflineBanner(); $("#expense-dialog").close(); showToast("Saved on this device. It will sync when you're online."); renderTab();
        } catch (storageError) { $("#expense-error").textContent = storageError.message || "This device is out of storage space. Stay connected and try again."; }
      } else $("#expense-error").textContent = error.message;
    }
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
    if (event.submitter?.value === "cancel") return;
    event.preventDefault();
    const button = $("#create-trip-submit");
    button.disabled = true; $("#trip-error").textContent = "";
    try {
      const rows = $$("[data-trip-member-index]", $("#trip-member-contacts"));
      const participants = rows.map(row => $("[name=participant_name]", row).value.trim());
      const contacts = rows.map(row => ({ participant_name: $("[name=participant_name]", row).value.trim(), email: $("[name=email]", row).value.trim(), phone: $("[name=phone]", row).value.trim() }));
      if (participants.some(name => !name)) throw new Error("Enter a name for every person in the trip.");
      if (new Set(participants.map(name => name.toLowerCase())).size !== participants.length) throw new Error("Each person needs a unique name.");
      const missing = contacts.find(contact => !contact.email && !contact.phone);
      if (missing) throw new Error(`Add an email or phone number for ${missing.participant_name}.`);
      const trip = await api("/api/trips", { method: "POST", body: JSON.stringify({ name: $("#trip-name-input").value.trim(), participants, contacts, currency: $("#trip-currency-input").value.trim().toUpperCase() }) });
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
  async function saveExport(blob, filename, mime) {
    if (window.BudgetNative) {
      if (blob.size > 20 * 1024 * 1024) throw new Error("This export exceeds the 20 MB Android save limit.");
      const data = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1]);
        reader.onerror = () => reject(new Error("Could not prepare the file."));
        reader.readAsDataURL(blob);
      });
      const extension = mime === "text/csv" ? ".csv" : ".json";
      filename = filename.slice(0, -extension.length).slice(0, 110) + extension;
      window.BudgetNative.postMessage(JSON.stringify({ type: "download", filename, mime, data }));
      showToast("Choose where to save the file.");
      return;
    }
    if (navigator.userAgent.includes("BudgetSplitterAndroid/")) {
      throw new Error("Update Android System WebView to save files in the app.");
    }
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = filename; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast("Download started.");
  }
  async function exportCsv() {
    try {
      const result = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/export.csv`);
      await saveExport(new Blob([result.csv], { type: "text/csv;charset=utf-8" }), result.filename || "trip-expenses.csv", "text/csv");
    } catch (error) { showToast(error.message, true); }
  }
  async function exportBackup() {
    try {
      const data = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/backup`);
      await saveExport(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
        `${state.trip.name.replace(/[^\p{L}\p{N}-]+/gu, "-")}-backup.json`, "application/json");
    } catch (error) { showToast(error.message, true); }
  }
  async function restoreBackupFile(file) {
    if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      if (!confirm("Restore this backup as a new trip? Your existing trips will stay unchanged.")) return;
      const restored = await api("/api/trips/restore", { method: "POST", body: JSON.stringify(data) });
      await loadDashboard(); await openTrip(restored.trip_id); showToast("Backup restored as a new trip.");
    } catch (error) { showToast(error.message || "That backup file could not be restored.", true); }
    finally { $("#restore-file").value = ""; }
  }
  function printTripReport() {
    const balances = state.balances?.balances || {};
    $("#print-report").innerHTML = `<h1>${escapeHtml(state.trip.name)} · Trip report</h1><p>${escapeHtml(state.trip.participants.join(" · "))} · Reporting in ${escapeHtml(state.trip.currency)} · Generated ${escapeHtml(new Date().toLocaleString())}</p><h2>Group spend</h2><strong>${escapeHtml(state.budget?.total?.spent || `${state.trip.currency} 0.00`)}</strong><h2>Balances</h2><ul>${Object.entries(balances).map(([person, value]) => `<li><strong>${escapeHtml(person)}</strong>: ${escapeHtml(value)}</li>`).join("")}</ul><h2>Suggested transfers</h2><ul>${(state.balances?.settlements || []).map(item => `<li>${escapeHtml(item.from)} pays ${escapeHtml(item.to)} · ${escapeHtml(item.amount)}</li>`).join("") || "<li>All settled up</li>"}</ul><h2>Expense ledger</h2><table><thead><tr><th>Date</th><th>Expense</th><th>Paid by</th><th>Category</th><th>Amount</th></tr></thead><tbody>${state.expenses.map(item => `<tr><td>${escapeHtml(item.spent_on)}</td><td>${escapeHtml(item.description)}</td><td>${escapeHtml(item.paid_by)}</td><td>${escapeHtml(categoryNames[item.category] || item.category)}</td><td>${escapeHtml(item.amount_in_trip_currency)}</td></tr>`).join("")}</tbody></table>`;
    document.body.classList.add("printing-report");
    window.addEventListener("afterprint", () => { document.body.classList.remove("printing-report"); $("#print-report").classList.add("hidden"); }, { once: true });
    $("#print-report").classList.remove("hidden"); window.print();
  }

  window.budgetSplitterSyncTheme = syncNativeTheme;
  window.budgetSplitterHandleBack = () => {
    const dialog = $("dialog[open]");
    if (dialog) { dialog.close(); return true; }
    if ($(".app-shell").classList.contains("mobile-nav-open")) { setMobileNav(false, true); return true; }
    if (state.trip) { void returnDashboard(); return true; }
    return false;
  };
  $("#today-label").textContent = new Date().toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  let savedTheme = "postcard";
  try { savedTheme = localStorage.getItem(themeStorageKey) || "postcard"; } catch { /* Use the default theme for this page. */ }
  applyTheme(savedTheme, false);
  window.addEventListener("online", syncOfflineExpenses);
  $("#offline-retry").addEventListener("click", syncOfflineExpenses);
  $("#offline-recover").addEventListener("click", () => {
    const owner = state.user?.id;
    if (!owner || !confirm("Assign older offline entries for your accessible trips to this account? Continue only if you created those entries.")) return;
    const queue = pendingExpenses().map(item => !item.owner_id && state.trips.some(trip => trip.trip_id === item.trip_id)
      ? { ...item, owner_id: owner } : item);
    localStorage.setItem(outboxKey, JSON.stringify(queue));
    updateOfflineBanner();
    void syncOfflineExpenses();
  });
  if ("serviceWorker" in navigator && !state.demo) navigator.serviceWorker.register("/sw.js").catch(() => {});
  applyCurrencyOptions(fallbackCurrencies);
  loadCurrencyOptions().catch(() => {});
  $("#new-trip-button").addEventListener("click", showTripDialog);
  $("#empty-create-button").addEventListener("click", showTripDialog);
  $("#trip-form").addEventListener("submit", createTrip);
  $("#trip-continue").addEventListener("click", showTripMembersStep);
  $("#trip-back").addEventListener("click", showTripDetailsStep);
  $("#trip-dialog-close").addEventListener("click", () => $("#trip-dialog").close());
  $("#trip-member-count").addEventListener("input", renderTripMemberContacts);
  $("#trip-dialog").addEventListener("close", () => { $("#trip-form").reset(); $("#trip-currency-input").value = "USD"; showTripDetailsStep(); });
  $("#invite-friend-button").addEventListener("click", showInviteDialog);
  $("#invite-form").addEventListener("submit", createInvite);
  $("#transfer-ownership-button").addEventListener("click", async () => {
    const form = $("#transfer-ownership-form");
    form.reset();
    $("#transfer-ownership-error").textContent = "";
    try {
      const members = await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/ownership`);
      if (!members.length) throw new Error("Invite a member who has joined the trip before transferring ownership.");
      form.elements.user_id.innerHTML = members.map(member => `<option value="${escapeHtml(member.user_id)}">${escapeHtml(member.participant_name)} · ${escapeHtml(member.role)}</option>`).join("");
      $("#transfer-ownership-dialog").showModal();
    } catch (error) { showToast(error.message, true); }
  });
  $("#transfer-ownership-close").addEventListener("click", () => $("#transfer-ownership-dialog").close());
  $("#transfer-ownership-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    $("#transfer-ownership-error").textContent = "";
    try {
      await api(`/api/trips/${encodeURIComponent(state.trip.trip_id)}/ownership`, { method: "POST", body: JSON.stringify({
        user_id: data.get("user_id"), password: data.get("password"), confirmation: data.get("confirmation")
      }) });
      form.reset();
      $("#transfer-ownership-dialog").close();
      await loadDashboard();
      await loadTripDetails();
      showToast("Trip ownership transferred.");
    } catch (error) { $("#transfer-ownership-error").textContent = error.message; }
    finally { button.disabled = false; }
  });
  $("#auth-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!event.currentTarget.reportValidity()) return;
    if (["forgot", "verify", "reset"].includes(authMode)) submitAccountAction();
    else authenticateAccount(authMode);
  });
  bindAuthSwitch();
  $("#auth-forgot").addEventListener("click", () => setAuthMode("forgot"));
  $("#password-toggle").addEventListener("click", event => {
    const password = $("#auth-password");
    const reveal = password.type === "password";
    password.type = reveal ? "text" : "password";
    event.currentTarget.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
  });
  $("#profile-button").addEventListener("click", showProfile);
  $("#avatar-settings").addEventListener("click", showProfile);
  $("#profile-close").addEventListener("click", () => $("#profile-dialog").close());
  $("#profile-about-button").addEventListener("click", () => { $("#profile-dialog").close(); showAbout(); });
  $("#sidebar-about-button").addEventListener("click", showAbout);
  $("#about-close").addEventListener("click", () => $("#about-dialog").close());
  $("#sign-out-button").addEventListener("click", signOut);
  $("#delete-account-button").addEventListener("click", () => {
    $("#delete-account-form").reset();
    $("#delete-account-error").textContent = "";
    $("#delete-account-dialog").showModal();
  });
  $("#delete-account-close").addEventListener("click", () => $("#delete-account-dialog").close());
  $("#delete-account-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    $("#delete-account-error").textContent = "";
    try {
      await api("/api/account/delete", { method: "POST", body: JSON.stringify({
        password: data.get("password"), confirmation: data.get("confirmation"),
        delete_owned_trips: data.get("delete_owned_trips") === "on"
      }) });
      localStorage.setItem(outboxKey, JSON.stringify(pendingExpenses().filter(item => item.owner_id !== state.user?.id)));
      form.reset();
      $("#delete-account-dialog").close();
      await signOut();
      $("#auth-status").textContent = "Your account was deleted.";
    } catch (error) { $("#delete-account-error").textContent = error.message; }
    finally { button.disabled = false; }
  });
  $("#theme-button").addEventListener("click", showThemeDialog);
  $("#theme-close").addEventListener("click", () => $("#theme-dialog").close());
  $$("[data-theme-choice]").forEach(button => button.addEventListener("click", () => applyTheme(button.dataset.themeChoice)));
  $("#notifications-button").addEventListener("click", showNotifications);
  $("#notifications-close").addEventListener("click", () => $("#notifications-dialog").close());
  $("#claim-trip-button").addEventListener("click", showClaimTripDialog);
  $("#join-invite-button").addEventListener("click", joinTripByLink);
  $("#load-claim-trips").addEventListener("click", loadClaimableTrips);
  $("#claim-trip-form").addEventListener("submit", claimTrip);
  $("#expense-form").addEventListener("submit", saveExpense);
  $("#expense-date").addEventListener("input", updateExpenseDateDay);
  $("#expense-date").addEventListener("change", updateExpenseDateDay);
  $("#expense-date-trigger").addEventListener("click", () => {
    if ($("#expense-calendar").hidden) openExpenseCalendar();
    else closeExpenseCalendar(true);
  });
  $("#calendar-prev").addEventListener("click", () => moveCalendarMonth(-1));
  $("#calendar-next").addEventListener("click", () => moveCalendarMonth(1));
  $("#calendar-today").addEventListener("click", () => chooseExpenseDate(localDateValue()));
  $("#calendar-close").addEventListener("click", () => closeExpenseCalendar(true));
  $("#expense-date-field").addEventListener("keydown", handleCalendarKeys);
  document.addEventListener("pointerdown", event => {
    if (!$("#expense-calendar").hidden && !$("#expense-date-field").contains(event.target)) closeExpenseCalendar();
  });
  $("#expense-currency").addEventListener("input", () => updateExchangeRate());
  $("#expense-receipt").addEventListener("change", () => { if ($("#expense-receipt").files[0]) $("#remove-receipt").checked = false; });
  $("#scan-receipt").addEventListener("click", scanReceiptText);
  $("#receipt-close").addEventListener("click", () => $("#receipt-dialog").close());
  $("#split-mode").addEventListener("change", () => renderSplitPeople(state.editing?.split || null));
  $("#lookup-expense-rate").addEventListener("click", lookupHistoricalExpenseRate);
  $("#add-expense-button").addEventListener("click", showExpenseDialog);
  $("#add-person-button").addEventListener("click", addParticipant);
  $("#export-button").addEventListener("click", exportCsv);
  $("#backup-button").addEventListener("click", exportBackup);
  $("#restore-button").addEventListener("click", () => $("#restore-file").click());
  $("#restore-file").addEventListener("change", event => restoreBackupFile(event.target.files[0]));
  $("#print-button").addEventListener("click", printTripReport);
  $("#back-to-trips").addEventListener("click", returnDashboard);
  $("#refresh-button").addEventListener("click", refreshCurrent);
  function setMobileNav(open, restoreFocus = false) {
    $(".app-shell").classList.toggle("mobile-nav-open", open);
    $("#mobile-menu-toggle").setAttribute("aria-expanded", String(open));
    if (open) $("#mobile-nav-close").focus();
    else if (restoreFocus) $("#mobile-menu-toggle").focus();
  }
  $("#mobile-menu-toggle").addEventListener("click", () => setMobileNav(true));
  $("#mobile-nav-close").addEventListener("click", () => setMobileNav(false, true));
  $("#mobile-nav-scrim").addEventListener("click", () => setMobileNav(false, true));
  $("#app-sidebar").addEventListener("click", event => {
    if (event.target.closest("button:not(.mobile-nav-close), a")) setMobileNav(false);
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && $(".app-shell").classList.contains("mobile-nav-open")) setMobileNav(false, true);
  });
  window.matchMedia("(min-width: 761px)").addEventListener("change", event => { if (event.matches) setMobileNav(false); });
  $("#nav-trips").addEventListener("click", returnDashboard);
  $$(".tab").forEach(tab => tab.addEventListener("click", () => { void selectTripTab(tab.dataset.tab); }));
  $("#trip-view").addEventListener("click", event => {
    const target = event.target.closest("[data-goto]");
    if (target) { void selectTripTab(target.dataset.goto); }
    if (event.target.closest("[data-add-expense]")) showExpenseDialog();
  });
  if (accountAction) {
    showAuthPage();
    setAuthMode(accountAction.mode);
  } else if (state.demo) {
    document.body.classList.add("demo-mode");
    $("#demo-banner").classList.remove("hidden");
    $("#new-trip-button").disabled = true;
    $("#empty-create-button").disabled = true;
    $("#add-expense-button").disabled = true;
    $("#add-person-button").disabled = true;
    loadDashboard().catch(error => showToast(error.message, true));
  } else {
    // A persistent, HttpOnly session cookie survives an Android process restart.
    (async () => {
      try {
        const response = await fetch("/api/auth/me", {
          headers: state.token ? { Authorization: `Bearer ${state.token}` } : {}
        });
        if (!response.ok) throw new Error("Sign in to continue.");
        await loadDashboard();
        await acceptPendingInvite();
      } catch {
        state.token = "";
        sessionStorage.removeItem("budget_splitter_token");
        showAuthPage();
        setAuthMode("login");
      }
    })();
  }
  let refreshingTrip = false;
  setInterval(() => {
    if (!refreshingTrip && state.trip && document.visibilityState === "visible" && !$("dialog[open]") &&
        !document.activeElement?.matches("input, textarea, select")) {
      refreshingTrip = true;
      loadTripDetails().then(async () => {
        state.notifications = await api("/api/notifications").catch(() => state.notifications);
        renderNotificationCount();
      }).catch(() => {}).finally(() => { refreshingTrip = false; });
    }
  }, 60_000);
})();
