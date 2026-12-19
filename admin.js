const TOKEN_KEY = "dmsProjectAdminToken";
const ADMIN_PAGES = [
  "dashboard", "terminal", "users", "user-actions", "payments", "devices", "landing", "settings",
];
let adminToken = "";
let currentAdminId = null;
let selectedAdminUser = null;
let relayLogTimer = null;
let relayLogRefreshPending = false;
let paymentProofObjectUrl = null;
let landingContent = null;
let landingDraftMedia = {
  logo_url: "",
  home_video_url: "",
  demo_video_url: "",
};

const $ = id => document.getElementById(id);

function setError(id, message) {
  const element = $(id);
  if (element) element.textContent = message || "";
}

function getAdminPageFromHash() {
  const page = window.location.hash.slice(1);
  return ADMIN_PAGES.includes(page) ? page : "dashboard";
}

function setAdminPage(page) {
  const activePage = ADMIN_PAGES.includes(page) ? page : "dashboard";
  const pageContent = document.querySelector(".admin-page-content");
  if (pageContent) {
    pageContent.classList.toggle("is-terminal-view", activePage === "terminal");
  }

  document.querySelectorAll("[data-admin-page-view]").forEach(view => {
    view.hidden = view.dataset.adminPageView !== activePage;
  });
  const navigationPage = activePage === "user-actions" ? "users" : activePage;
  document.querySelectorAll("[data-admin-page]").forEach(button => {
    const active = button.dataset.adminPage === navigationPage;
    button.classList.toggle("active", active);
    if (active) {
      button.setAttribute("aria-current", "page");
    } else {
      button.removeAttribute("aria-current");
    }
  });

  return activePage;
}

function navigateAdminPage(page) {
  const activePage = setAdminPage(page);
  const url = `${window.location.pathname}#${activePage}`;
  if (window.location.pathname + window.location.hash !== url) {
    history.pushState({ view: activePage }, "", url);
  }
}

function setAdminNavOpen(open) {
  const sidebar = document.querySelector(".admin-sidebar");
  const toggle = $("adminNavToggle");
  if (!sidebar || !toggle) return;

  sidebar.classList.toggle("is-open", open);
  toggle.setAttribute("aria-expanded", String(open));
  toggle.setAttribute(
    "aria-label",
    open ? "Close admin navigation" : "Open admin navigation",
  );
}

function toast(message, type = "success") {
  const container = $("toastContainer");
  if (!container) return;

  const item = document.createElement("div");
  item.className = `toast ${type === "error" ? "error" : ""}`;
  item.textContent = message;
  container.append(item);

  requestAnimationFrame(() => item.classList.add("show"));

  setTimeout(() => {
    item.classList.remove("show");
    setTimeout(() => item.remove(), 260);
  }, 3200);
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers || {});
  if (adminToken) headers.Authorization = `Bearer ${adminToken}`;

  const response = await fetch(path, Object.assign({}, options, { headers }));

  let body = {};
  try {
    body = await response.json();
  } catch {
    body = {};
  }

  if (!response.ok) {
    const error = new Error(body.detail || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }

  return body;
}

function expirePreviousAdminSession() {
  const previousToken = sessionStorage.getItem(TOKEN_KEY);
  sessionStorage.removeItem(TOKEN_KEY);
  if (!previousToken) return;

  fetch("/api/auth/logout", {
    method: "POST",
    headers: { Authorization: `Bearer ${previousToken}` },
  }).then(response => {
    if (!response.ok) {
      console.warn("Previous System Admin session could not be revoked:", response.status);
    }
  }).catch(error => {
    console.warn("Could not revoke the previous System Admin session:", error);
  });
}

function showAdminView(show) {
  $("loginView").hidden = show;
  $("adminView").hidden = !show;
  document.body.classList.toggle("admin-authenticated", show);
  setAdminNavOpen(false);

  const page = show ? setAdminPage(getAdminPageFromHash()) : null;
  const url = show
    ? `${window.location.pathname}#${page}`
    : window.location.pathname;
  if (window.location.pathname + window.location.hash !== url) {
    history.pushState({ view: page || "login" }, "", url);
  }
}

async function login(event) {
  event.preventDefault();
  setError("loginError", "");

  const button = event.currentTarget.querySelector("button[type='submit']");
  button.disabled = true;

  try {
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        identifier: $("identifier").value.trim(),
        password: $("password").value,
      }),
    });

    const rawBody = await response.text();
    let body = {};

    try {
      body = rawBody ? JSON.parse(rawBody) : {};
    } catch {
      throw new Error(
        `Login endpoint returned non-JSON (${response.status} ${response.statusText || ""}). ` +
        "The server may be stale or unavailable."
      );
    }

    if (!response.ok) throw new Error(body.detail || "Login failed");

    adminToken = body.access_token;
    sessionStorage.setItem(TOKEN_KEY, adminToken);

    await loadAdmin();
    toast("Logged in successfully");
  } catch (error) {
    adminToken = "";
    sessionStorage.removeItem(TOKEN_KEY);
    setError("loginError", error.message);
  } finally {
    button.disabled = false;
  }
}

async function logout() {
  if (relayLogTimer !== null) {
    clearInterval(relayLogTimer);
    relayLogTimer = null;
  }
  if (adminToken) {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch {
      // Clear the browser session even if the server session already expired.
    }
  }

  adminToken = "";
  currentAdminId = null;
  sessionStorage.removeItem(TOKEN_KEY);

  $("ownerServiceKeysTable").replaceChildren();
  $("ownerServiceKeysTableWrap").hidden = true;
  $("ownerServiceKeysStatus").textContent = "Keys are hidden until requested.";
  setError("ownerServiceKeysError", "");
  showAdminView(false);
  $("password").value = "";
  toast("Logged out");
}

function setStat(id, value) {
  $(id).textContent = value === null || value === undefined ? "—" : String(value);
}

function renderStats(database) {
  setStat("databaseName", database.database_name);
  setStat("databaseSize", database.database_size);
  setStat("userCount", database.users);
  setStat("activeSessions", database.active_sessions);
  setStat("projectAdminCount", database.project_admins);
  setStat("disabledCount", database.disabled_users);
}

async function refreshRelayLogs() {
  if (relayLogRefreshPending || !adminToken) return;
  relayLogRefreshPending = true;
  const status = $("relayLogStatus");
  try {
    const result = await api("/api/admin/logs?limit=300");
    if (!Array.isArray(result.lines)
        || result.lines.some(line => typeof line !== "string")) {
      throw new Error("Server returned an invalid log response.");
    }
    const output = $("relayLogOutput");
    renderRelayLogLines(output, result.lines);
    output.scrollTop = output.scrollHeight;
    status.textContent = `Updated ${new Date().toLocaleTimeString()}`;
    status.classList.remove("terminal-status-error");
  } catch (error) {
    status.textContent = `Log error: ${error.message}`;
    status.classList.add("terminal-status-error");
    if (error.status === 401 || error.status === 403) {
      if (relayLogTimer !== null) {
        clearInterval(relayLogTimer);
        relayLogTimer = null;
      }
    }
  } finally {
    relayLogRefreshPending = false;
  }
}

function renderRelayLogLines(output, lines) {
  const entries = lines.length ? lines : ["No server output recorded yet."];
  const fragment = document.createDocumentFragment();

  entries.forEach((line, index) => {
    const severity = /\b(?:ERROR|CRITICAL|FATAL|EXCEPTION|TRACEBACK)\b|\bFAIL(?:ED|URE)?\b/i.test(line)
      ? "error"
      : /\b(?:WARNING|WARN)\b/i.test(line)
        ? "warning"
        : "";
    const entry = document.createElement("span");
    entry.className = severity ? `terminal-line terminal-line--${severity}` : "terminal-line";
    entry.textContent = line;
    fragment.append(entry);
    if (index < entries.length - 1) fragment.append(document.createTextNode("\n"));
  });

  output.replaceChildren(fragment);
}

function startRelayLogPolling() {
  if (relayLogTimer !== null) clearInterval(relayLogTimer);
  refreshRelayLogs();
  relayLogTimer = setInterval(refreshRelayLogs, 5000);
}

function showEntityPushTokenForm(show) {
  $("entityPushTokenForm").hidden = !show;
  $("editEntityPushToken").hidden = show;
  $("cancelEntityPushTokenEdit").hidden = !show;
}

async function editEntityPushToken() {
  const button = $("editEntityPushToken");
  button.disabled = true;
  setError("entityPushTokenError", "");
  try {
    const result = await api("/api/admin/settings/entity-push-token/reveal", {
      method: "POST",
    });
    if (typeof result.token !== "string" || !result.token) {
      throw new Error("The saved token was not returned.");
    }
    $("entityPushToken").value = result.token;
    showEntityPushTokenForm(true);
    $("entityPushToken").focus();
    $("entityPushToken").select();
  } catch (error) {
    setError("entityPushTokenError", error.message);
    toast(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function revealOwnerServiceKeys() {
  const button = $("revealOwnerServiceKeys");
  const table = $("ownerServiceKeysTable");
  button.disabled = true;
  table.replaceChildren();
  $("ownerServiceKeysTableWrap").hidden = true;
  $("ownerServiceKeysStatus").textContent = "Loading owner keys…";
  setError("ownerServiceKeysError", "");

  try {
    const result = await api("/api/admin/owner-service-keys", { method: "POST" });
    const labels = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
    for (const serviceKey of result.keys) {
      const row = document.createElement("tr");
      const categoryCell = document.createElement("td");
      categoryCell.textContent = labels[serviceKey.category] || serviceKey.category;
      const keyCell = document.createElement("td");
      const keyText = document.createElement("code");
      keyText.textContent = serviceKey.service_key;
      keyCell.append(keyText);
      const expiryCell = document.createElement("td");
      expiryCell.textContent = serviceKey.expires_at
        ? new Date(serviceKey.expires_at).toLocaleString()
        : "Never";
      const actionCell = document.createElement("td");
      actionCell.append(makeButton("Copy", "secondary", async () => {
        try {
          await navigator.clipboard.writeText(serviceKey.service_key);
          setError("ownerServiceKeysError", "");
          toast("Service key copied");
        } catch {
          setError("ownerServiceKeysError", "Copy failed. Select and copy the key manually.");
        }
      }));
      row.append(categoryCell, keyCell, expiryCell, actionCell);
      table.append(row);
    }
    $("ownerServiceKeysTableWrap").hidden = false;
    $("ownerServiceKeysStatus").textContent = "Owner keys are active for all three categories.";
  } catch (error) {
    $("ownerServiceKeysStatus").textContent = "Owner keys could not be loaded.";
    setError("ownerServiceKeysError", error.message);
    toast(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

function makeButton(text, className, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.className = `button ${className}`;
  button.addEventListener("click", handler);
  return button;
}

function makeStatus(value) {
  const badge = document.createElement("span");
  badge.className = `status-badge${value ? "" : " off"}`;
  badge.textContent = value ? "Yes" : "No";
  return badge;
}

function renderUsers(users) {
  const table = $("usersTable");
  table.replaceChildren();

  if (!users.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 9;
    cell.textContent = "No users found.";
    row.append(cell);
    table.append(row);
    return;
  }

  for (const user of users) {
    const row = document.createElement("tr");

    const userCell = document.createElement("td");
    userCell.className = "user-cell";
    const name = document.createElement("strong");
    name.textContent = user.username;
    const email = document.createElement("span");
    email.textContent = user.email;
    userCell.append(name, email);

    const roleCell = document.createElement("td");
    roleCell.textContent = "User";

    const approvedCell = document.createElement("td");
    approvedCell.append(makeStatus(user.approved));

    const disabledCell = document.createElement("td");
    disabledCell.append(makeStatus(user.disabled));

    const sessionsCell = document.createElement("td");
    sessionsCell.append(makeStatus(user.active_sessions > 0));
    sessionsCell.append(document.createTextNode(` ${user.active_sessions}`));

    const deviceCell = document.createElement("td");
    deviceCell.className = "device-mac";
    deviceCell.textContent = user.device_mac || "Not registered";

    const subscriptionCell = document.createElement("td");
    const expiry = user.subscription_expires_at ? new Date(user.subscription_expires_at) : null;
    const daysRemaining = expiry && !Number.isNaN(expiry.getTime())
      ? Math.max(0, Math.ceil((expiry.getTime() - Date.now()) / 86400000))
      : null;
    subscriptionCell.textContent = user.subscription_plan
      ? `${user.subscription_plan} · ${daysRemaining === null ? "no expiry" : `${daysRemaining} days`}`
      : "Not assigned";

    const createdCell = document.createElement("td");
    createdCell.textContent = new Date(user.created_at).toLocaleString();

    const actionsCell = document.createElement("td");
    actionsCell.className = "row-actions";
    const edit = makeButton("Manage", "secondary", () => openUserActions(user));
    edit.setAttribute("aria-label", `Manage ${user.username}`);
    actionsCell.append(edit);
    row.append(
      userCell, roleCell, approvedCell, disabledCell, sessionsCell,
      deviceCell, subscriptionCell, createdCell, actionsCell,
    );
    table.append(row);
  }
}

function renderUserPlanOrders(orders) {
  const table = $("userPlanOrdersTable");
  table.replaceChildren();
  if (!orders.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.textContent = "No purchased plans.";
    row.append(cell);
    table.append(row);
    return;
  }

  const labels = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
  for (const order of orders) {
    const row = document.createElement("tr");
    const planCell = document.createElement("td");
    planCell.textContent =
      `${order.key_count} key(s) · ${order.duration_months} month(s)`;
    const categoriesCell = document.createElement("td");
    categoriesCell.textContent = (order.categories || [])
      .map(category => labels[category] || category).join(", ");
    const amountCell = document.createElement("td");
    amountCell.textContent = `$${order.amount_usd} USD`;
    const paymentCell = document.createElement("td");
    paymentCell.textContent =
      `${order.payment_method} · ${order.payment_reference}`;
    const statusCell = document.createElement("td");
    statusCell.textContent = order.status;
    const dateCell = document.createElement("td");
    dateCell.textContent = new Date(order.created_at).toLocaleString();
    row.append(
      planCell, categoriesCell, amountCell, paymentCell, statusCell, dateCell,
    );
    table.append(row);
  }
}

function renderUserServiceKeys(keys) {
  const table = $("userServiceKeysTable");
  table.replaceChildren();
  if (!keys.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 4;
    cell.textContent = "No service keys have been issued.";
    row.append(cell);
    table.append(row);
    return;
  }

  const labels = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
  for (const serviceKey of keys) {
    const row = document.createElement("tr");
    const categoryCell = document.createElement("td");
    categoryCell.textContent =
      labels[serviceKey.category] || serviceKey.category;
    const keyCell = document.createElement("td");
    const keyText = document.createElement("code");
    keyText.textContent = serviceKey.service_key;
    keyCell.append(keyText);
    const statusCell = document.createElement("td");
    statusCell.textContent = serviceKey.status;
    const expiryCell = document.createElement("td");
    expiryCell.textContent = serviceKey.expires_at
      ? new Date(serviceKey.expires_at).toLocaleString()
      : "Never";
    row.append(categoryCell, keyCell, statusCell, expiryCell);
    table.append(row);
  }
}

async function openUserActions(user) {
  selectedAdminUser = user;
  $("userActionsTitle").textContent = `Manage ${user.username}`;
  $("userActionsEmail").textContent = user.email;
  $("userActionsRole").textContent = "User";
  $("userActionsFullName").textContent = user.full_name || "Not provided";
  $("userActionsLocation").textContent =
    [user.country, user.city].filter(Boolean).join(" · ") || "Not provided";
  $("userActionsSessions").textContent = String(user.active_sessions);
  $("userActionsDevice").textContent = user.device_mac || "Not registered";
  $("userActionsSubscription").textContent = user.subscription_plan || "Not assigned";
  $("userActionsSubscriptionExpiry").textContent = user.subscription_expires_at
    ? new Date(user.subscription_expires_at).toLocaleString()
    : "No expiry";
  $("userActionApproved").checked = Boolean(user.approved);
  $("userActionDisabled").checked = Boolean(user.disabled);
  $("userActionAllowSecondDevice").checked = Boolean(user.allow_second_device);
  $("userActionsError").textContent = "";
  $("userDetailsStatus").textContent = "Loading account, plan, and service key details…";
  renderUserPlanOrders([]);
  renderUserServiceKeys([]);

  const isCurrentAdmin = user.id === currentAdminId;
  $("revokeUserSessionsButton").disabled = isCurrentAdmin;
  $("deleteUserButton").disabled = isCurrentAdmin;
  $("deleteUserDeviceButton").disabled = !user.device_mac;
  $("setUserDeviceButton").textContent = user.device_mac ? "Replace device" : "Add device";
  navigateAdminPage("user-actions");

  try {
    const result = await api(`/api/admin/users/${user.id}/details`);
    if (selectedAdminUser?.id !== user.id) return;
    const account = result.account;
    $("userActionsFullName").textContent = account.full_name || "Not provided";
    $("userActionsLocation").textContent =
      [account.country, account.city].filter(Boolean).join(" · ") || "Not provided";
    $("userDetailsStatus").textContent = "";
    renderUserPlanOrders(account.plan_orders || []);
    renderUserServiceKeys(account.service_keys || []);
  } catch (error) {
    if (selectedAdminUser?.id === user.id) {
      $("userDetailsStatus").textContent = "";
      setError("userActionsError", error.message);
    }
  }
}

async function reloadUsersFromActionPage() {
  if (getAdminPageFromHash() === "user-actions") {
    navigateAdminPage("users");
  }
  await loadAdmin();
}

async function saveUserActions(event) {
  event.preventDefault();
  if (!selectedAdminUser) return;
  setError("userActionsError", "");

  try {
    await api(`/api/admin/users/${selectedAdminUser.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        role: "user",
        approved: $("userActionApproved").checked,
        disabled: $("userActionDisabled").checked,
        allow_second_device: $("userActionAllowSecondDevice").checked,
      }),
    });
    toast("User updated");
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("userActionsError", error.message);
    toast(error.message, "error");
  }
}

async function deleteSelectedUserDevice() {
  if (!selectedAdminUser) return;
  if (!window.confirm(
    `Delete the registered device for ${selectedAdminUser.username}? This will sign out active app sessions.`
  )) return;

  try {
    const result = await api(`/api/admin/users/${selectedAdminUser.id}/device/reset`, {
      method: "POST",
    });
    toast(`Device reset; ${result.revoked} session(s) revoked`);
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("userActionsError", error.message);
    toast(error.message, "error");
  }
}

async function setSelectedUserDevice() {
  if (!selectedAdminUser) return;
  const user = selectedAdminUser;
  const deviceMac = window.prompt(
    `Enter the device MAC address for ${user.username}:`,
    user.device_mac || "",
  );
  if (deviceMac === null || !deviceMac.trim()) return;
  if (user.device_mac && !window.confirm(
    `Replace ${user.username}'s registered device? Active app sessions on the old device will be revoked.`
  )) return;

  try {
    await api(`/api/admin/users/${user.id}/device`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_mac: deviceMac.trim() }),
    });
    toast("Registered device updated");
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("userActionsError", error.message);
    toast(error.message, "error");
  }
}

async function revokeSelectedUserSessions() {
  if (!selectedAdminUser || selectedAdminUser.id === currentAdminId) return;
  try {
    await api(`/api/admin/users/${selectedAdminUser.id}/revoke-sessions`, { method: "POST" });
    toast("Sessions revoked");
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("userActionsError", error.message);
    toast(error.message, "error");
  }
}

async function deleteSelectedUser() {
  if (!selectedAdminUser || selectedAdminUser.id === currentAdminId) return;
  if (!window.confirm(`Delete ${selectedAdminUser.username}? This cannot be undone.`)) return;
  try {
    await api(`/api/admin/users/${selectedAdminUser.id}`, { method: "DELETE" });
    selectedAdminUser = null;
    toast("User deleted");
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("userActionsError", error.message);
    toast(error.message, "error");
  }
}

function renderReviewRequests(tableId, requests, kind) {
  const table = $(tableId);
  table.replaceChildren();
  if (!requests.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.textContent = "No pending requests.";
    row.append(cell);
    table.append(row);
    return;
  }

  for (const request of requests) {
    const row = document.createElement("tr");
    const userCell = document.createElement("td");
    userCell.textContent = `${request.username} (${request.email})`;
    row.append(userCell);

    if (kind === "subscription") {
      for (const value of [
        request.plan,
        request.payment_reference || "—",
        new Date(request.created_at).toLocaleString(),
      ]) {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      }
    } else {
      for (const value of [
        request.current_device_mac || "None",
        request.requested_device_mac,
        new Date(request.created_at).toLocaleString(),
      ]) {
        const cell = document.createElement("td");
        cell.textContent = value;
        row.append(cell);
      }
    }

    const actions = document.createElement("td");
    actions.className = "row-actions";
    for (const [label, approve] of [["Approve", true], ["Reject", false]]) {
      actions.append(makeButton(label, approve ? "primary" : "danger", async () => {
        try {
          await api(`/api/admin/${kind}-requests/${request.id}/review`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ approve }),
          });
          toast(`${kind === "device" ? "Device" : "Subscription"} request ${approve ? "approved" : "rejected"}`);
          await loadAdmin();
        } catch (error) {
          setError("adminError", error.message);
          toast(error.message, "error");
        }
      }));
    }
    row.append(actions);
    table.append(row);
  }
}

function renderPlanOrders(orders) {
  const table = $("planOrdersTable");
  table.replaceChildren();
  if (!orders.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 7;
    cell.textContent = "No pending plan payments.";
    row.append(cell);
    table.append(row);
    return;
  }

  const categoryNames = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
  for (const order of orders) {
    const row = document.createElement("tr");
    const values = [
      `${order.username} (${order.email})`,
      `${order.key_count} key(s) · ${order.duration_months} month(s) · $${order.amount_usd}`,
      (order.categories || []).map(category => categoryNames[category] || category).join(", "),
      landingContent?.payment_methods?.find(method => method.id === order.payment_method)?.label
        || order.payment_method,
      order.payment_reference,
      new Date(order.created_at).toLocaleString(),
    ];
    for (const value of values) {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.append(cell);
    }

    const actions = document.createElement("td");
    actions.className = "row-actions";
    actions.append(makeButton("Screenshot", "secondary", () => showPaymentProof(order)));
    for (const [label, approve] of [["Approve", true], ["Reject", false]]) {
      actions.append(makeButton(label, approve ? "primary" : "danger", async () => {
        try {
          await api(`/api/admin/plan-orders/${order.id}/review`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ approve }),
          });
          toast(approve ? "Payment approved and service keys issued" : "Payment rejected");
          await loadAdmin();
        } catch (error) {
          setError("adminError", error.message);
          toast(error.message, "error");
        }
      }));
    }
    row.append(actions);
    table.append(row);
  }
}

async function apiBlob(path) {
  const headers = {};
  if (adminToken) headers.Authorization = `Bearer ${adminToken}`;
  const response = await fetch(path, { headers });
  if (!response.ok) {
    let message = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      message = body.detail || message;
    } catch {}
    throw new Error(message);
  }
  return response.blob();
}

async function showPaymentProof(order) {
  setError("paymentProofError", "");
  try {
    const blob = await apiBlob(`/api/admin/plan-orders/${order.id}/proof`);
    if (!["image/jpeg", "image/png", "image/webp"].includes(blob.type)) {
      throw new Error("The payment proof is not a supported image.");
    }
    if (paymentProofObjectUrl) URL.revokeObjectURL(paymentProofObjectUrl);
    paymentProofObjectUrl = URL.createObjectURL(blob);
    $("paymentProofImage").src = paymentProofObjectUrl;
    $("paymentProofDialog").showModal();
  } catch (error) {
    setError("adminError", error.message);
    toast(error.message, "error");
  }
}

const CMS_COPY_FIELDS = [
  "brand_name", "hero_kicker", "hero_title", "hero_description",
  "features_title", "features_intro", "plan_title", "plan_description",
  "download_title", "download_description", "user_management_title",
  "user_management_description", "tutorial_title",
  "tutorial_description", "contact_title", "contact_description",
  "footer_description", "risk_notice", "terms_of_use_text",
  "privacy_policy_text", "refund_policy_text", "footer_text",
];
const CMS_SECTION_COPY_FIELDS = {
  home: ["brand_name", "hero_kicker", "hero_title", "hero_description"],
  features: ["features_title", "features_intro"],
  plans: ["plan_title", "plan_description"],
  download: ["download_title", "download_description"],
  "user-management": [
    "user_management_title",
    "user_management_description",
  ],
  tutorials: ["tutorial_title", "tutorial_description"],
  contacts: ["contact_title", "contact_description"],
  payments: [],
  footer: [
    "footer_description", "risk_notice", "terms_of_use_text",
    "privacy_policy_text", "refund_policy_text", "footer_text",
  ],
};
const CMS_SECTION_FIELDS = {
  home: [...CMS_SECTION_COPY_FIELDS.home, "logo_url"],
  "home-video": ["home_video_url"],
  "demo-video": ["demo_video_url"],
  features: [...CMS_SECTION_COPY_FIELDS.features, "features"],
  plans: [...CMS_SECTION_COPY_FIELDS.plans, "prices_usd"],
  download: [...CMS_SECTION_COPY_FIELDS.download],
  "user-management": [...CMS_SECTION_COPY_FIELDS["user-management"]],
  tutorials: [...CMS_SECTION_COPY_FIELDS.tutorials, "tutorials"],
  contacts: [...CMS_SECTION_COPY_FIELDS.contacts, "contacts"],
  payments: ["payment_methods"],
  footer: [...CMS_SECTION_COPY_FIELDS.footer],
};
const CMS_SECTION_LABELS = {
  home: "Home section",
  "home-video": "Home video",
  "demo-video": "Watch demo video",
  features: "Features section",
  plans: "Plans section",
  download: "Download section",
  "user-management": "User Management section",
  tutorials: "Tutorials section",
  contacts: "Contact section",
  payments: "Payment methods",
  footer: "Footer and policies",
};
const FIXED_BRAND_LOGO_IDS = new Set([
  "visa", "mastercard", "binance", "telegram", "whatsapp", "email", "live-chat",
]);

function cmsField(item, labelText, name, value, type = "input", readOnly = false) {
  const label = document.createElement("label");
  label.textContent = labelText;
  const control = type === "textarea"
    ? document.createElement("textarea")
    : document.createElement("input");
  control.dataset.field = name;
  control.value = value || "";
  control.readOnly = readOnly;
  if (type !== "textarea") control.type = type;
  label.append(control);
  return label;
}

function cmsBrandLogo(url, label) {
  const image = document.createElement("img");
  image.className = "cms-media-preview cms-brand-logo-preview";
  image.alt = `${label} logo`;
  image.hidden = !url;
  if (url) image.src = url;
  return image;
}

function cmsAction(text, handler, className = "secondary") {
  const button = makeButton(text, className, handler);
  button.classList.add("cms-action");
  return button;
}

function cmsMediaInput(
  item,
  kind,
  value,
  labelText,
  fieldName = "image_url",
  section = "tutorials",
) {
  const label = document.createElement("label");
  label.className = "cms-upload-field";
  label.textContent = labelText;
  const input = document.createElement("input");
  input.type = "file";
  input.accept = kind === "image"
    ? "image/jpeg,image/png,image/webp"
    : "video/mp4,video/webm";
  input.dataset.mediaKind = kind;
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      const url = await uploadLandingMedia(file, kind, section);
      item.querySelector(`[data-field="${fieldName}"]`).value = url;
      const preview = item.querySelector(`[data-media-preview="${fieldName}"]`);
      if (preview) {
        preview.src = url;
        preview.hidden = false;
      }
    } catch (error) {
      setError("landingContentError", error.message);
    }
  });
  label.append(input);
  const preview = document.createElement("img");
  preview.className = "cms-media-preview";
  preview.dataset.mediaPreview = fieldName;
  preview.alt = labelText;
  preview.src = value || "";
  preview.hidden = !value;
  const clear = document.createElement("button");
  clear.type = "button";
  clear.className = "button secondary cms-action";
  clear.textContent = "Remove uploaded image";
  clear.addEventListener("click", () => {
    item.querySelector(`[data-field="${fieldName}"]`).value = "";
    input.value = "";
    preview.removeAttribute("src");
    preview.hidden = true;
  });
  label.append(preview, clear);
  return label;
}

function reorderCmsItem(item, direction) {
  const sibling = direction < 0 ? item.previousElementSibling : item.nextElementSibling;
  if (!sibling) return;
  if (direction < 0) item.parentElement.insertBefore(item, sibling);
  else item.parentElement.insertBefore(sibling, item);
}

function renderCmsFeatures(features) {
  const container = $("cmsFeatures");
  container.replaceChildren();
  for (const feature of features) {
    const item = document.createElement("article");
    item.className = "cms-item";
    item.append(
      cmsField(item, "Feature ID", "id", feature.id),
      cmsField(item, "Title", "title", feature.title),
      cmsField(item, "Description", "description", feature.description, "textarea"),
      cmsAction("Remove feature", () => item.remove(), "danger"),
    );
    container.append(item);
  }
}

function renderCmsPaymentMethods(methods) {
  const container = $("cmsPaymentMethods");
  container.replaceChildren();
  for (const method of methods) {
    const item = document.createElement("article");
    item.className = "cms-item";
    const fixedBrand = FIXED_BRAND_LOGO_IDS.has(method.id);
    item.append(
      cmsField(item, "Method ID", "id", method.id, "input", fixedBrand),
      cmsField(item, "Display name", "label", method.label, "input", fixedBrand),
      cmsBrandLogo(method.logo_url, method.label),
    );
    const enabledLabel = document.createElement("label");
    enabledLabel.className = "cms-checkbox";
    const enabled = document.createElement("input");
    enabled.type = "checkbox";
    enabled.dataset.field = "enabled";
    enabled.checked = method.enabled === true;
    enabledLabel.append(enabled, document.createTextNode("Enabled"));
    item.append(enabledLabel);
    item.append(
      cmsField(item, "Payment instructions", "instructions", method.instructions, "textarea"),
      cmsField(item, "Payment URL (HTTPS)", "payment_url", method.payment_url, "url"),
    );
    const qrUrl = document.createElement("input");
    qrUrl.type = "hidden";
    qrUrl.dataset.field = "qr_url";
    qrUrl.value = method.qr_url || "";
    item.append(
      qrUrl,
      cmsMediaInput(
        item,
        "image",
        method.qr_url,
        "QR image (optional)",
        "qr_url",
        "payments",
      ),
    );
    item.append(cmsAction("Remove method", () => item.remove(), "danger"));
    container.append(item);
  }
}

function renderCmsContacts(contacts) {
  const container = $("cmsContacts");
  container.replaceChildren();
  for (const contact of contacts) {
    const item = document.createElement("article");
    item.className = "cms-item";
    const fixedBrand = FIXED_BRAND_LOGO_IDS.has(contact.id);
    item.append(
      cmsField(item, "Contact ID", "id", contact.id, "input", fixedBrand),
      cmsField(item, "Display name", "label", contact.label, "input", fixedBrand),
      cmsField(item, "Link (HTTPS, mailto:, or tel:)", "url", contact.url),
      cmsBrandLogo(contact.logo_url, contact.label),
    );
    item.append(
      cmsAction("Move up", () => reorderCmsItem(item, -1)),
      cmsAction("Move down", () => reorderCmsItem(item, 1)),
      cmsAction("Remove contact", () => item.remove(), "danger"),
    );
    container.append(item);
  }
}

function renderCmsTutorials(tutorials) {
  const container = $("cmsTutorials");
  container.replaceChildren();
  for (const tutorial of tutorials) {
    const item = document.createElement("article");
    item.className = "cms-item cms-tutorial-item";
    const steps = Array.isArray(tutorial.steps) ? tutorial.steps.join("\n") : "";
    item.append(
      cmsField(item, "Tutorial ID", "id", tutorial.id),
      cmsField(item, "Title", "title", tutorial.title),
      cmsField(item, "Summary", "summary", tutorial.summary, "textarea"),
      cmsField(item, "Instructions (one per line)", "steps", steps, "textarea"),
    );
    const imageUrl = document.createElement("input");
    imageUrl.type = "hidden";
    imageUrl.dataset.field = "image_url";
    imageUrl.value = tutorial.image_url || "";
    item.append(
      imageUrl,
      cmsMediaInput(item, "image", tutorial.image_url, "Tutorial screenshot (optional)"),
    );
    item.append(
      cmsAction("Move up", () => reorderCmsItem(item, -1)),
      cmsAction("Move down", () => reorderCmsItem(item, 1)),
      cmsAction("Remove tutorial", () => item.remove(), "danger"),
    );
    container.append(item);
  }
}

function fillLandingSection(section, content) {
  for (const field of CMS_SECTION_COPY_FIELDS[section] || []) {
    const input = document.querySelector(`[data-cms-copy="${field}"]`);
    input.value = content[field] || "";
  }

  if (section === "home") {
    landingDraftMedia.logo_url = content.logo_url || "";
    $("cmsLogoFile").value = "";
    $("cmsLogoPreview").src = landingDraftMedia.logo_url;
    $("cmsLogoPreview").hidden = !landingDraftMedia.logo_url;
  } else if (section === "home-video") {
    landingDraftMedia.home_video_url = content.home_video_url || "";
    $("cmsHomeVideoFile").value = "";
    $("cmsHomeVideoPreview").src = landingDraftMedia.home_video_url;
    $("cmsHomeVideoPreview").hidden = !landingDraftMedia.home_video_url;
  } else if (section === "demo-video") {
    landingDraftMedia.demo_video_url = content.demo_video_url || "";
    $("cmsVideoFile").value = "";
    $("cmsVideoPreview").src = landingDraftMedia.demo_video_url;
    $("cmsVideoPreview").hidden = !landingDraftMedia.demo_video_url;
  } else if (section === "features") {
    renderCmsFeatures(content.features);
  } else if (section === "plans") {
    for (const input of document.querySelectorAll("[data-price-keys]")) {
      input.value = content.prices_usd[input.dataset.priceKeys][input.dataset.priceMonths];
    }
  } else if (section === "contacts") {
    renderCmsContacts(content.contacts);
  } else if (section === "payments") {
    renderCmsPaymentMethods(content.payment_methods);
  } else if (section === "tutorials") {
    renderCmsTutorials(content.tutorials);
  }
}

function fillLandingContent(content) {
  landingContent = content;
  for (const section of Object.keys(CMS_SECTION_FIELDS)) {
    fillLandingSection(section, content);
  }
}

function readCmsItems(selector, fields) {
  return [...document.querySelectorAll(selector)].map(item => {
    const result = {};
    for (const field of fields) {
      const control = item.querySelector(`[data-field="${field}"]`);
      if (field === "enabled") result[field] = control.checked;
      else if (field === "steps") {
        result[field] = control.value.split(/\r?\n/).map(step => step.trim()).filter(Boolean);
      } else result[field] = control.value.trim();
    }
    return result;
  });
}

function collectLandingContent() {
  const content = {};
  for (const field of CMS_COPY_FIELDS) {
    content[field] = document.querySelector(`[data-cms-copy="${field}"]`).value.trim();
  }
  content.logo_url = landingDraftMedia.logo_url;
  content.home_video_url = landingDraftMedia.home_video_url;
  content.demo_video_url = landingDraftMedia.demo_video_url;
  content.features = readCmsItems("#cmsFeatures .cms-item", ["id", "title", "description"]);
  content.prices_usd = { "1": {}, "2": {}, "3": {} };
  for (const input of document.querySelectorAll("[data-price-keys]")) {
    content.prices_usd[input.dataset.priceKeys][input.dataset.priceMonths] = Number(input.value);
  }
  content.contacts = readCmsItems(
    "#cmsContacts .cms-item",
    ["id", "label", "url"],
  );
  content.payment_methods = readCmsItems(
    "#cmsPaymentMethods .cms-item",
    ["id", "label", "enabled", "instructions", "payment_url", "qr_url"],
  );
  content.tutorials = readCmsItems(
    "#cmsTutorials .cms-item",
    ["id", "title", "summary", "steps", "image_url"],
  );
  return content;
}

function cmsMediaStatus(section) {
  if (section === "home-video") return $("cmsHomeVideoUploadStatus");
  if (section === "demo-video") return $("cmsDemoVideoUploadStatus");
  return $("cmsMediaStatus");
}

async function uploadLandingMedia(file, kind, section) {
  const limit = kind === "image" ? 5 * 1024 * 1024 : 100 * 1024 * 1024;
  if (file.size > limit) {
    throw new Error(`${kind === "image" ? "Image" : "Video"} must be no larger than ${limit / (1024 * 1024)} MB.`);
  }
  setError("landingContentError", "");
  const status = cmsMediaStatus(section);
  status.textContent = `Uploading ${file.name}…`;
  const result = await api(`/api/admin/landing-media?kind=${kind}`, {
    method: "POST",
    headers: { "Content-Type": file.type },
    body: file,
  });
  status.textContent =
    `${file.name} uploaded. Save the ${CMS_SECTION_LABELS[section]} to publish it.`;
  return result.url;
}

async function loadLandingContent() {
  const result = await api("/api/admin/landing-content");
  if (!result.content || !Array.isArray(result.content.features)
      || !Array.isArray(result.content.payment_methods)
      || !Array.isArray(result.content.tutorials)) {
    throw new Error("The landing page content response is invalid.");
  }
  fillLandingContent(result.content);
}

async function saveLandingSection(event) {
  const button = event.currentTarget;
  const section = button.dataset.saveLandingSection;
  const fields = CMS_SECTION_FIELDS[section];
  const sectionElement = button.closest("[data-cms-section]");
  const status = document.querySelector(`[data-cms-status="${section}"]`);
  if (!fields || !sectionElement || !landingContent) {
    setError("landingContentError", "The landing page section is unavailable.");
    return;
  }

  const invalidControl = [...sectionElement.querySelectorAll("input,textarea,select")]
    .find(control => !control.checkValidity());
  if (invalidControl) {
    invalidControl.reportValidity();
    return;
  }

  setError("landingContentError", "");
  status.textContent = "";
  const draft = collectLandingContent();
  const content = JSON.parse(JSON.stringify(landingContent));
  for (const field of fields) content[field] = draft[field];

  const saveButtons = [...document.querySelectorAll("[data-save-landing-section]")];
  const sectionControls = [
    ...sectionElement.querySelectorAll("input,textarea,select,button"),
  ];
  const previousDisabledState = sectionControls.map(control => control.disabled);
  saveButtons.forEach(saveButton => { saveButton.disabled = true; });
  sectionControls.forEach(control => { control.disabled = true; });
  try {
    const result = await api("/api/admin/landing-content", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(content),
    });
    landingContent = result.content;
    fillLandingSection(section, result.content);
    if (
      section === "home" || section === "home-video" || section === "demo-video"
      || section === "payments" || section === "tutorials"
    ) {
      cmsMediaStatus(section).textContent = "";
    }
    status.textContent = `${CMS_SECTION_LABELS[section]} saved.`;
    toast(`${CMS_SECTION_LABELS[section]} saved`);
  } catch (error) {
    setError("landingContentError", error.message);
    status.textContent = `Save failed: ${error.message}`;
    toast(error.message, "error");
  } finally {
    sectionControls.forEach((control, index) => {
      control.disabled = previousDisabledState[index];
    });
    saveButtons.forEach(saveButton => { saveButton.disabled = false; });
  }
}

async function loadAdmin() {
  setError("adminError", "");

  try {
    const status = await api("/api/admin/status");
    currentAdminId = status.user.id;
    const roleLabel = status.user.role === "project_admin"
      ? "System Admin"
      : status.user.role;
    $("adminIdentity").textContent = `${status.user.username} (${roleLabel})`;

    renderStats(status.database);

    const [users, tokenSettings, planOrders, deviceRequests] = await Promise.all([
      api("/api/admin/users"),
      api("/api/admin/settings/entity-push-token"),
      api("/api/admin/plan-orders"),
      api("/api/admin/device-requests"),
    ]);
    await loadLandingContent();
    renderUsers(users.users);
    renderPlanOrders(planOrders.orders);
    renderReviewRequests("deviceRequestsTable", deviceRequests.requests, "device");
    const tokenStatus = $("entityPushTokenStatus");
    tokenStatus.textContent = tokenSettings.configured ? "Configured" : "Not configured";
    tokenStatus.classList.toggle("off", !tokenSettings.configured);
    $("entityPushToken").value = "";
    showEntityPushTokenForm(!tokenSettings.configured);

    showAdminView(true);
    startRelayLogPolling();
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      await logout();
    } else {
      setError("adminError", error.message);
      toast(error.message, "error");
    }
    throw error;
  }
}

async function saveEntityPushToken(event) {
  event.preventDefault();
  setError("entityPushTokenError", "");

  const button = event.currentTarget.querySelector("button[type='submit']");
  button.disabled = true;
  try {
    await api("/api/admin/settings/entity-push-token", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: $("entityPushToken").value }),
    });

    $("entityPushToken").value = "";
    $("entityPushTokenStatus").textContent = "Configured";
    $("entityPushTokenStatus").classList.remove("off");
    showEntityPushTokenForm(false);
    toast("Token saved. Desktop users must log out and back in to use it.");
  } catch (error) {
    setError("entityPushTokenError", error.message);
    toast(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function createUser(event) {
  event.preventDefault();
  setError("createError", "");

  try {
    await api("/api/admin/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: $("newUsername").value.trim(),
        email: $("newEmail").value.trim(),
        password: $("newPassword").value,
        role: "user",
        approved: $("newApproved").checked,
        disabled: $("newDisabled").checked,
        subscription_plan: $("newSubscriptionPlan").value || null,
      }),
    });

    $("createDialog").close();
    event.currentTarget.reset();
    toast("User created");
    await loadAdmin();
  } catch (error) {
    setError("createError", error.message);
    toast(error.message, "error");
  }
}

function openSubscriptionDialog(user) {
  $("subscriptionUserId").value = String(user.id);
  $("subscriptionUserName").textContent = `Subscription for ${user.username}`;
  $("adminSubscriptionPlan").value = user.subscription_plan || "monthly";
  $("extendSubscription").checked = Boolean(user.subscription_expires_at);
  setError("subscriptionError", "");
  $("subscriptionDialog").showModal();
}

async function saveSubscription(event) {
  event.preventDefault();
  setError("subscriptionError", "");
  try {
    await api(`/api/admin/users/${$("subscriptionUserId").value}/subscription`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        plan: $("adminSubscriptionPlan").value,
        extend: $("extendSubscription").checked,
      }),
    });
    $("subscriptionDialog").close();
    toast("Subscription updated");
    await reloadUsersFromActionPage();
  } catch (error) {
    setError("subscriptionError", error.message);
    toast(error.message, "error");
  }
}

function openPasswordDialog(user) {
  $("passwordUserId").value = String(user.id);
  $("passwordUserName").textContent = `Reset password for ${user.username}`;
  $("resetPassword").value = "";
  setError("passwordError", "");
  $("passwordDialog").showModal();
}

async function resetPassword(event) {
  event.preventDefault();
  setError("passwordError", "");

  try {
    await api(`/api/admin/users/${$("passwordUserId").value}/password`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("resetPassword").value }),
    });

    $("passwordDialog").close();
    toast("Password reset successful");
  } catch (error) {
    setError("passwordError", error.message);
    toast(error.message, "error");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("loginForm").addEventListener("submit", login);
  $("logoutButton").addEventListener("click", logout);
  $("adminNavToggle").addEventListener("click", () => {
    setAdminNavOpen($("adminNavToggle").getAttribute("aria-expanded") !== "true");
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") setAdminNavOpen(false);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 760) setAdminNavOpen(false);
  });
  document.querySelectorAll("[data-admin-page]").forEach(button => {
    button.addEventListener("click", () => {
      navigateAdminPage(button.dataset.adminPage);
      setAdminNavOpen(false);
    });
  });

  $("refreshButton").addEventListener("click", () => {
    loadAdmin().catch(() => {});
  });

  $("createUserButton").addEventListener("click", () => {
    $("createUserForm").reset();
    setError("createError", "");
    $("createDialog").showModal();
  });

  $("createUserForm").addEventListener("submit", createUser);
  $("subscriptionForm").addEventListener("submit", saveSubscription);
  $("passwordForm").addEventListener("submit", resetPassword);
  $("userActionsForm").addEventListener("submit", saveUserActions);
  $("backToUsersButton").addEventListener("click", () => navigateAdminPage("users"));
  $("resetUserPasswordButton").addEventListener("click", () => {
    if (selectedAdminUser) openPasswordDialog(selectedAdminUser);
  });
  $("setUserDeviceButton").addEventListener("click", setSelectedUserDevice);
  $("deleteUserDeviceButton").addEventListener("click", deleteSelectedUserDevice);
  $("setUserSubscriptionButton").addEventListener("click", () => {
    if (selectedAdminUser) openSubscriptionDialog(selectedAdminUser);
  });
  $("revokeUserSessionsButton").addEventListener("click", revokeSelectedUserSessions);
  $("deleteUserButton").addEventListener("click", deleteSelectedUser);
  $("entityPushTokenForm").addEventListener("submit", saveEntityPushToken);
  $("landingContentForm").addEventListener("submit", event => {
    event.preventDefault();
  });
  document.querySelectorAll("[data-save-landing-section]").forEach(button => {
    button.addEventListener("click", saveLandingSection);
  });
  $("addCmsFeature").addEventListener("click", () => {
    const features = readCmsItems("#cmsFeatures .cms-item", ["id", "title", "description"]);
    features.push({ id: `feature-${Date.now()}`, title: "", description: "" });
    renderCmsFeatures(features);
  });
  $("addCmsPaymentMethod").addEventListener("click", () => {
    const methods = readCmsItems(
      "#cmsPaymentMethods .cms-item",
      ["id", "label", "enabled", "instructions", "payment_url", "qr_url"],
    );
    methods.push({
      id: `payment-${Date.now()}`,
      label: "",
      enabled: false,
      instructions: "",
      payment_url: "",
      qr_url: "",
    });
    renderCmsPaymentMethods(methods);
  });
  $("addCmsContact").addEventListener("click", () => {
    const contacts = readCmsItems(
      "#cmsContacts .cms-item",
      ["id", "label", "url"],
    );
    contacts.push({ id: `contact-${Date.now()}`, label: "", url: "" });
    renderCmsContacts(contacts);
  });
  $("addCmsTutorial").addEventListener("click", () => {
    const tutorials = readCmsItems(
      "#cmsTutorials .cms-item",
      ["id", "title", "summary", "steps", "image_url"],
    );
    tutorials.push({
      id: `tutorial-${Date.now()}`,
      title: "",
      summary: "",
      steps: [],
      image_url: "",
    });
    renderCmsTutorials(tutorials);
  });
  $("cmsLogoFile").addEventListener("change", async event => {
    const file = event.currentTarget.files[0];
    if (!file) return;
    try {
      landingDraftMedia.logo_url = await uploadLandingMedia(file, "image", "home");
      $("cmsLogoPreview").src = landingDraftMedia.logo_url;
      $("cmsLogoPreview").hidden = false;
    } catch (error) {
      setError("landingContentError", error.message);
    }
  });
  $("cmsHomeVideoFile").addEventListener("change", async event => {
    const file = event.currentTarget.files[0];
    if (!file) return;
    try {
      landingDraftMedia.home_video_url = await uploadLandingMedia(
        file,
        "video",
        "home-video",
      );
      $("cmsHomeVideoPreview").src = landingDraftMedia.home_video_url;
      $("cmsHomeVideoPreview").hidden = false;
    } catch (error) {
      setError("landingContentError", error.message);
    }
  });
  $("cmsVideoFile").addEventListener("change", async event => {
    const file = event.currentTarget.files[0];
    if (!file) return;
    try {
      landingDraftMedia.demo_video_url = await uploadLandingMedia(
        file,
        "video",
        "demo-video",
      );
      $("cmsVideoPreview").src = landingDraftMedia.demo_video_url;
      $("cmsVideoPreview").hidden = false;
    } catch (error) {
      setError("landingContentError", error.message);
    }
  });
  $("clearCmsLogo").addEventListener("click", () => {
    landingDraftMedia.logo_url = "";
    $("cmsLogoFile").value = "";
    $("cmsLogoPreview").removeAttribute("src");
    $("cmsLogoPreview").hidden = true;
  });
  $("clearCmsHomeVideo").addEventListener("click", () => {
    landingDraftMedia.home_video_url = "";
    $("cmsHomeVideoFile").value = "";
    $("cmsHomeVideoPreview").removeAttribute("src");
    $("cmsHomeVideoPreview").hidden = true;
  });
  $("clearCmsVideo").addEventListener("click", () => {
    landingDraftMedia.demo_video_url = "";
    $("cmsVideoFile").value = "";
    $("cmsVideoPreview").removeAttribute("src");
    $("cmsVideoPreview").hidden = true;
  });
  $("closePaymentProof").addEventListener("click", () => {
    $("paymentProofDialog").close();
  });
  $("paymentProofDialog").addEventListener("close", () => {
    $("paymentProofImage").removeAttribute("src");
    if (paymentProofObjectUrl) URL.revokeObjectURL(paymentProofObjectUrl);
    paymentProofObjectUrl = null;
  });
  $("refreshRelayLogs").addEventListener("click", refreshRelayLogs);
  $("editEntityPushToken").addEventListener("click", editEntityPushToken);
  $("revealOwnerServiceKeys").addEventListener("click", revealOwnerServiceKeys);
  $("cancelEntityPushTokenEdit").addEventListener("click", () => {
    $("entityPushToken").value = "";
    setError("entityPushTokenError", "");
    showEntityPushTokenForm(false);
  });

  document.querySelectorAll("[data-close-dialog]").forEach(button => {
    button.addEventListener("click", () => {
      $(button.dataset.closeDialog).close();
    });
  });

  window.addEventListener("popstate", () => {
    showAdminView(Boolean(adminToken));
  });

  expirePreviousAdminSession();
  showAdminView(false);
});