const form = document.getElementById("signupForm");
const submit = document.getElementById("signupButton");
const signupMessage = document.getElementById("signupMessage");
const loginForm = document.getElementById("landingLoginForm");
const loginButton = document.getElementById("landingLoginButton");
const loginMessage = document.getElementById("landingLoginMessage");
const forgotPasswordForm = document.getElementById("forgotPasswordForm");
const forgotPasswordMessage = document.getElementById("forgotPasswordMessage");
const passwordResetForm = document.getElementById("passwordResetForm");
const passwordResetMessage = document.getElementById("passwordResetMessage");
const resetConfirmationCode = document.getElementById("resetConfirmationCode");
const resendResetConfirmation = document.getElementById("resendResetConfirmation");
const downloadLink = document.getElementById("downloadLink");
const downloadStatus = document.getElementById("downloadStatus");
const projectAdminLandingView = document.getElementById("projectAdminLandingView");
const projectAdminLandingIdentity = document.getElementById("projectAdminLandingIdentity");
const projectAdminLandingMessage = document.getElementById("projectAdminLandingMessage");
const projectAdminDownloadNow = document.getElementById("projectAdminDownloadNow");
const projectAdminDownloadCancel = document.getElementById("projectAdminDownloadCancel");
const SESSION_KEY = "dmsLandingSession";
const DEVICE_CLAIM_KEY = "dmsPendingDeviceClaim";
let installerAvailable = false;
let hasActiveServiceKey = false;
let hasProjectAdminDownloadAccess = false;
let downloadInProgress = false;
let landingToken = sessionStorage.getItem(SESSION_KEY) || "";
let projectAdminDownloadToken = "";
let projectAdminDownloadTokenExpiresAt = 0;
let planCatalog = null;
let autoSelectedPlanCategories = false;
let paymentSettings = {};
let landingContent = null;
let paymentSettingsError = "";
let pendingGatedAction = null;
let passwordResetChallengeToken = "";
let suspendedMainContent = null;

const initialHash = new URLSearchParams(location.hash.slice(1));
const claimFromUrl = initialHash.get("device-claim");
const openForgotPassword = initialHash.has("forgot-password");
if (claimFromUrl) {
  sessionStorage.setItem(DEVICE_CLAIM_KEY, claimFromUrl);
}
if (claimFromUrl || openForgotPassword) {
  history.replaceState(null, "", `${location.pathname}${location.search}`);
}
if (openForgotPassword) {
  landingToken = "";
  sessionStorage.removeItem(SESSION_KEY);
}

function setMessage(element, text, type = "") {
  element.textContent = text || "";
  element.className = `message${type ? ` ${type}` : ""}`;
}

function showAuthMode(mode) {
  document.getElementById("signupCard").hidden = mode !== "signup";
  document.getElementById("loginCard").hidden = mode !== "login";
  document.getElementById("forgotPasswordCard").hidden = true;
  document.getElementById("passwordResetCard").hidden = true;
  projectAdminLandingView.hidden = true;
  document.getElementById("publicView").hidden = false;
  document.getElementById("publicPlans").hidden = false;
  document.getElementById("accountView").hidden = true;
  document.querySelector(".auth-switch").hidden = false;
  document.getElementById("landingUserButton").hidden = true;
  document.getElementById("landingLogout").hidden = true;
  document.querySelectorAll("[data-auth-view]").forEach(button => {
    button.hidden = false;
    button.setAttribute("aria-pressed", String(button.dataset.authView === mode));
  });
}

function showForgotPasswordView() {
  passwordResetChallengeToken = "";
  resetPasswordResetForm();
  showAuthMode("login");
  document.getElementById("loginCard").hidden = true;
  document.getElementById("forgotPasswordCard").hidden = false;
  document.querySelector(".auth-switch").hidden = true;
  scrollToSection("user-management");
}

function showPasswordResetView() {
  resetPasswordResetForm();
  showAuthMode("login");
  document.getElementById("loginCard").hidden = true;
  document.getElementById("passwordResetCard").hidden = false;
  document.querySelector(".auth-switch").hidden = true;
  scrollToSection("user-management");
}

function resetPasswordResetForm() {
  passwordResetForm.reset();
  resetConfirmationCode.value = "";
  setMessage(passwordResetMessage, "");
}

function showProjectAdminLandingView(username) {
  document.getElementById("signupCard").hidden = true;
  document.getElementById("loginCard").hidden = true;
  projectAdminLandingView.hidden = false;
  document.getElementById("publicView").hidden = false;
  document.getElementById("publicPlans").hidden = false;
  document.getElementById("accountView").hidden = true;
  projectAdminLandingIdentity.textContent = username || "System Admin";
  projectAdminDownloadNow.textContent = projectAdminDownloadToken
    ? "Go to free app download"
    : "Log in again to download";
  projectAdminDownloadCancel.hidden = !projectAdminDownloadToken;
  document.getElementById("landingUserButton").hidden = true;
  document.getElementById("landingLogout").hidden = true;
  document.querySelectorAll("[data-auth-view]").forEach(button => {
    button.hidden = true;
  });
}

function showAccountView(account) {
  document.getElementById("publicView").hidden = true;
  document.getElementById("signupCard").hidden = true;
  document.getElementById("loginCard").hidden = true;
  projectAdminLandingView.hidden = true;
  document.getElementById("accountView").hidden = false;
  document.getElementById("landingUserButton").hidden = false;
  document.getElementById("accountName").textContent = "My account";
  document.getElementById("accountUsername").textContent =
    account.username || "Not provided";
  document.getElementById("accountFullName").textContent =
    account.full_name || "Not provided";
  document.getElementById("accountEmail").textContent =
    account.email || "Not provided";
  document.getElementById("accountCountry").textContent =
    account.country || "Not provided";
  document.getElementById("accountCity").textContent =
    account.city || "Not provided";
  document.getElementById("accountSubscription").textContent =
    account.subscription_plan || "Not assigned";
  document.getElementById("accountSubscriptionExpiry").textContent =
    account.subscription_expires_at
      ? new Date(account.subscription_expires_at).toLocaleString()
      : "No expiry";
  document.getElementById("accountDevicePolicy").textContent =
    account.allow_second_device
      ? "System Admin approved this account for up to 3 devices using the same service key simultaneously."
      : "One device can use the app at a time. Signing in on another device automatically signs out the previous device. Ask System Admin to approve simultaneous use on up to 3 devices with the same service key.";
  document.getElementById("landingLogout").hidden = false;
  document.querySelectorAll("[data-auth-view]").forEach(button => {
    button.hidden = true;
  });

  const table = document.getElementById("devicesTable");
  table.replaceChildren();
  const activeMacs = (account.active_device_macs || []).filter(Boolean);
  const displayedMacs = activeMacs.length
    ? activeMacs
    : (account.device_mac ? [account.device_mac] : []);

  if (!displayedMacs.length) {
    const row = document.createElement("tr");
    const macCell = document.createElement("td");
    macCell.colSpan = 3;
    macCell.textContent = "No active device.";
    row.append(macCell);
    table.append(row);
  } else {
    displayedMacs.forEach(mac => {
      const row = document.createElement("tr");
      const macCell = document.createElement("td");
      const sessionsCell = document.createElement("td");
      const statusCell = document.createElement("td");
      const active = activeMacs.includes(normalizeMac(mac));
      macCell.textContent = mac;
      sessionsCell.textContent = active ? "1 active app session" : "—";
      statusCell.innerHTML = active
        ? '<span class="device-active-status"><span aria-hidden="true"></span>Active</span>'
        : "Registered";
      row.append(macCell, sessionsCell, statusCell);
      table.append(row);
    });
  }
  document.getElementById("deleteDeviceButton").disabled = !account.device_mac;
  document.getElementById("deleteDeviceButton").dataset.protected =
    hasActivePlanOrServiceKey(account) ? "true" : "false";
  renderServiceKeys(account.service_keys || [], account.plan_orders || []);
  renderPlanOrders(account.plan_orders || []);
  updatePlanPrice();
  refreshDownloadAccess();
}

function normalizeMac(value) {
  return String(value || "").replace(/[^a-z0-9]/gi, "").toLowerCase();
}

function hasActivePlanOrServiceKey(account) {
  if ((account.service_keys || []).some(key => key.status === "active")) return true;
  const now = Date.now();
  return (account.plan_orders || []).some(order => {
    if (order.status !== "approved" || !order.created_at) return false;
    const start = new Date(order.created_at);
    if (!Number.isFinite(start.getTime())) return false;
    const expiresAt = new Date(start);
    expiresAt.setMonth(expiresAt.getMonth() + Number(order.duration_months || 0));
    return expiresAt.getTime() > now;
  });
}

async function api(path, options = {}, token = landingToken) {
  const headers = { ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const response = await fetch(path, { ...options, headers });
  const rawBody = await response.text();
  let body = {};
  try {
    body = rawBody ? JSON.parse(rawBody) : {};
  } catch {
    throw new Error(`Account service returned invalid JSON (${response.status}).`);
  }
  if (!response.ok) {
    const error = new Error(body.detail || `Request failed (${response.status}).`);
    error.status = response.status;
    throw error;
  }
  return body;
}

function setDownloadEnabled(enabled) {
  installerAvailable = enabled;
  downloadLink.setAttribute("aria-disabled", "false");
  downloadLink.dataset.ready = String(enabled);
  downloadLink.setAttribute("tabindex", "0");
}

async function refreshDownloadAccess() {
  setDownloadEnabled(false);
  hasActiveServiceKey = false;
  if (projectAdminDownloadToken) {
    if (Date.now() >= projectAdminDownloadTokenExpiresAt) {
      projectAdminDownloadToken = "";
      projectAdminDownloadTokenExpiresAt = 0;
      projectAdminDownloadCancel.hidden = true;
      showAuthMode("login");
      setMessage(loginMessage, "Download access expired. Please sign in again.", "error");
    } else {
      hasProjectAdminDownloadAccess = true;
      setDownloadEnabled(true);
      downloadStatus.textContent = "System Admin free download is ready.";
      downloadStatus.className = "message success";
      return;
    }
  }
  hasProjectAdminDownloadAccess = false;
  if (!landingToken) {
    downloadStatus.textContent =
      "Log in and get an active service key to download the Windows app.";
    downloadStatus.className = "message";
    return;
  }
  try {
    const result = await api("/api/app/download-info");
    hasActiveServiceKey = Boolean(result.has_active_service_key);
    if (!hasActiveServiceKey) {
      downloadStatus.textContent =
        "An active service key is required. Purchase a plan and wait for System Admin approval.";
      downloadStatus.className = "message error";
    } else if (!result.installer_available) {
      downloadStatus.textContent = "The Windows installer is not available yet.";
      downloadStatus.className = "message error";
    } else {
      setDownloadEnabled(Boolean(result.available));
      const sizeMb = result.size_bytes
        ? ` (${(result.size_bytes / (1024 * 1024)).toFixed(1)} MB)`
        : "";
      downloadStatus.textContent = `Windows installer is ready to download${sizeMb}.`;
      downloadStatus.className = result.available ? "message success" : "message error";
    }
  } catch (error) {
    downloadStatus.textContent = error.status === 401
      ? "Log in and get an active service key to download the Windows app."
      : error.message || "Could not verify download access.";
    downloadStatus.className = "message error";
  }
}

function scrollToSection(id) {
  const section = document.getElementById(id);
  if (!section) return;
  history.replaceState(null, "", `#${id}`);
  section.scrollIntoView({ behavior: "smooth", block: "start" });
}

function promptSignup(action, description) {
  pendingGatedAction = action;
  showAuthMode("signup");
  setMessage(
    signupMessage,
    `Create an account to ${description}.`,
    "error",
  );
  scrollToSection("user-management");
}

function openTutorialStep(id) {
  const detail = document.getElementById(`tutorialDetail-${id}`);
  const button = document.querySelector(`[data-tutorial-open="${id}"]`);
  if (!detail || !button) return;
  detail.hidden = false;
  button.textContent = "Tutorial step opened";
  button.setAttribute("aria-expanded", "true");
}

function continuePendingAction() {
  const action = pendingGatedAction;
  pendingGatedAction = null;
  if (!action) return;

  if (action === "plan") {
    scrollToSection("user-management");
    document.getElementById("planOrderForm").scrollIntoView({
      behavior: "smooth",
      block: "center",
    });
    document.getElementById("planKeyCount").focus({ preventScroll: true });
  } else if (action === "download") {
    scrollToSection("download");
    refreshDownloadAccess();
  } else if (action === "demo") {
    scrollToSection("home");
    playDemoVideo();
  } else if (action.startsWith("tutorial:")) {
    scrollToSection("tutorial");
    openTutorialStep(action.slice("tutorial:".length));
  } else if (action.startsWith("contact:")) {
    scrollToSection("contact");
    const contactId = action.slice("contact:".length);
    const button = [...document.querySelectorAll("[data-contact-action]")]
      .find(candidate => candidate.dataset.contactAction === contactId);
    if (button) openContact(button);
  }
}

function formatPlanAmount(amount) {
  return `$${Number(amount).toLocaleString("en-US")} USD`;
}

function renderPlanPrices() {
  const cards = document.getElementById("planCards");
  cards.replaceChildren();

  for (const keyCount of [1, 2, 3]) {
    const card = document.createElement("article");
    card.className = "plan-card";
    if (keyCount === 2) card.classList.add("plan-card-featured");

    const badge = document.createElement("div");
    badge.className = "plan-card-badge";
    badge.textContent = keyCount === 2 ? "POPULAR" : keyCount === 3 ? "COMPLETE SETUP" : "STARTER";

    const title = document.createElement("h3");
    title.textContent = `${keyCount} Service Key${keyCount === 1 ? "" : "s"}`;

    const description = document.createElement("p");
    description.className = "plan-card-description";
    description.textContent =
      keyCount === 1
        ? "Choose one cricket engine category."
        : keyCount === 2
          ? "Choose two different cricket engine categories."
          : "Includes Delivery, Wicket and Batsman.";

    const details = document.createElement("ul");
    details.className = "plan-card-details";
    [
      keyCount === 1 ? "1 distinct category" : `${keyCount} distinct categories`,
      "Account-bound service key",
      "System Admin payment review",
    ].forEach(detail => {
      const item = document.createElement("li");
      item.textContent = detail;
      details.append(item);
    });

    const options = document.createElement("div");
    options.className = "plan-duration-options";
    for (const months of planCatalog.months) {
      const amount = planCatalog.prices_usd[String(keyCount)]?.[String(months)];
      const option = document.createElement("label");
      option.className = "plan-duration-option";
      option.innerHTML = `<input type="radio" name="plan-card-${keyCount}" value="${months}" data-key-count="${keyCount}"><span>${months} month${months === 1 ? "" : "s"}</span><strong>${formatPlanAmount(amount)}</strong>`;
      options.append(option);
    }

    const buyButton = document.createElement("button");
    buyButton.type = "button";
    buyButton.className = "plan-card-buy";
    buyButton.textContent = "Buy";
    buyButton.disabled = true;
    options.addEventListener("change", () => {
      buyButton.disabled = false;
    });
    buyButton.dataset.keyCount = String(keyCount);
    card.append(badge, title, description, details, options, buyButton);
    cards.append(card);
  }
}

function closeDemoPlayer(scrollToTop = true) {
  const main = document.querySelector("main");
  const player = main.querySelector(".demo-player-view video");
  if (player) player.pause();
  if (!suspendedMainContent) return;

  main.replaceChildren(suspendedMainContent);
  suspendedMainContent = null;
  const homeVideo = main.querySelector("#demoMedia video");
  if (homeVideo) {
    homeVideo.play().catch(error => {
      setMessage(
        document.getElementById("homeDemoMessage"),
        error.message || "The demo video could not be played.",
        "error",
      );
    });
  }
  if (scrollToTop) {
    const watchButton = document.getElementById("watchDemoButton");
    if (watchButton) watchButton.focus({ preventScroll: true });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

function playDemoVideo() {
  if (!landingContent) {
    setMessage(
      document.getElementById("homeDemoMessage"),
      "Open the landing page through its server to load the demo video.",
      "error",
    );
    return;
  }
  const videoUrl = landingContent.demo_video_url;
  if (!videoUrl) {
    setMessage(
      document.getElementById("homeDemoMessage"),
      "The app walkthrough video has not been added yet.",
    );
    return;
  }

  const main = document.querySelector("main");
  const homeVideo = main.querySelector("#demoMedia video");
  if (homeVideo) homeVideo.pause();
  suspendedMainContent = document.createDocumentFragment();
  while (main.firstChild) suspendedMainContent.append(main.firstChild);

  const view = document.createElement("section");
  view.className = "demo-player-view";
  view.setAttribute("aria-labelledby", "demoPlayerTitle");
  const toolbar = document.createElement("div");
  toolbar.className = "demo-player-toolbar";
  const title = document.createElement("h1");
  title.id = "demoPlayerTitle";
  title.textContent = "Spider X app demo";
  const closeButton = document.createElement("button");
  closeButton.type = "button";
  closeButton.className = "button-secondary";
  closeButton.textContent = "Back";
  closeButton.addEventListener("click", () => closeDemoPlayer());
  toolbar.append(title, closeButton);

  const video = document.createElement("video");
  video.src = videoUrl;
  video.controls = true;
  video.autoplay = true;
  video.playsInline = true;
  video.preload = "auto";
  video.setAttribute("aria-label", "Spider X app demo with music");
  const message = document.createElement("p");
  message.className = "message";
  message.setAttribute("role", "status");
  view.append(toolbar, video, message);
  main.append(view);
  closeButton.focus();
  window.scrollTo({ top: 0, behavior: "smooth" });

  video.play().catch(error => {
    message.textContent = error.message || "The demo video could not be played.";
    message.classList.add("error");
  });
}

function renderLandingFeatures(features) {
  const grid = document.getElementById("featureGrid");
  grid.replaceChildren();
  features.forEach((feature, index) => {
    const card = document.createElement("article");
    card.className = "feature-card";
    const number = document.createElement("span");
    number.className = "feature-number";
    number.textContent = String(index + 1).padStart(2, "0");
    const title = document.createElement("h3");
    title.textContent = feature.title;
    const description = document.createElement("p");
    description.textContent = feature.description;
    card.append(number, title, description);
    grid.append(card);
  });
}

function renderLandingTutorials(tutorials) {
  const grid = document.getElementById("tutorialGrid");
  grid.replaceChildren();
  tutorials.forEach((tutorial, index) => {
    const card = document.createElement("article");
    card.className = "tutorial-card";
    const heading = document.createElement("div");
    heading.className = "tutorial-card-heading";
    const stepNumber = document.createElement("span");
    stepNumber.textContent = `STEP ${String(index + 1).padStart(2, "0")}`;
    const title = document.createElement("h3");
    title.textContent = tutorial.title;
    heading.append(stepNumber, title);
    card.append(heading);

    if (tutorial.image_url) {
      const image = document.createElement("img");
      image.className = "tutorial-screenshot";
      image.src = tutorial.image_url;
      image.alt = `${tutorial.title} screenshot`;
      const imageLink = document.createElement("a");
      imageLink.className = "tutorial-screenshot-link";
      imageLink.href = tutorial.image_url;
      imageLink.target = "_blank";
      imageLink.rel = "noopener noreferrer";
      imageLink.setAttribute(
        "aria-label",
        `Open full-size ${tutorial.title} screenshot in a new tab`,
      );
      imageLink.append(image);
      card.append(imageLink);
    } else {
      const placeholder = document.createElement("div");
      placeholder.className = "screenshot-placeholder";
      placeholder.textContent = "STEP-BY-STEP GUIDE";
      card.append(placeholder);
    }

    const summary = document.createElement("p");
    summary.textContent = tutorial.summary;
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.tutorialOpen = tutorial.id;
    button.setAttribute("aria-expanded", "false");
    button.textContent = "Open this tutorial step";
    const detail = document.createElement("div");
    detail.id = `tutorialDetail-${tutorial.id}`;
    detail.className = "tutorial-detail";
    detail.hidden = true;
    const list = document.createElement("ol");
    for (const instruction of tutorial.steps) {
      const item = document.createElement("li");
      item.textContent = instruction;
      list.append(item);
    }
    detail.append(list);
    card.append(summary, button, detail);
    grid.append(card);
  });
}

function renderLandingContacts(contacts) {
  const grid = document.getElementById("contactGrid");
  grid.replaceChildren();
  for (const contact of contacts) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "contact-card";
    button.dataset.contactAction = contact.id;
    button.dataset.contactUrl = contact.url;
    const heading = document.createElement("div");
    heading.className = "contact-card-heading";
    if (contact.logo_url) {
      const logo = document.createElement("img");
      logo.className = "contact-card-logo";
      logo.src = contact.logo_url;
      logo.alt = `${contact.label} logo`;
      heading.append(logo);
    }
    const title = document.createElement("strong");
    title.textContent = contact.label;
    heading.append(title);
    const details = document.createElement("span");
    details.textContent = contact.url ? "Open contact" : "Not configured";
    button.disabled = !contact.url;
    button.append(heading, details);
    grid.append(button);
  }
}

function renderFooterContacts(contacts) {
  const container = document.getElementById("footerContacts");
  container.replaceChildren();
  const availableContacts = contacts.filter(contact =>
    typeof contact.url === "string"
    && /^(https:\/\/|mailto:|tel:)/i.test(contact.url)
  );
  if (!availableContacts.length) {
    const message = document.createElement("span");
    message.textContent = "Support channels coming soon.";
    container.append(message);
    return;
  }

  for (const contact of availableContacts) {
    const link = document.createElement("a");
    link.href = contact.url;
    if (contact.logo_url) {
      const logo = document.createElement("img");
      logo.className = "footer-contact-logo";
      logo.src = contact.logo_url;
      logo.alt = "";
      link.append(logo);
    }
    const label = document.createElement("span");
    label.textContent = contact.label;
    link.append(label);
    if (contact.url.startsWith("https://")) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    container.append(link);
  }
}

function renderLandingContent(content) {
  landingContent = content;
  document.getElementById("downloadAppLogo").src = content.logo_url || "/landing-logo.png";
  document.getElementById("footerDescription").textContent = content.footer_description;
  document.getElementById("footerRisk").textContent = content.risk_notice;
  document.getElementById("landingFooter").textContent = content.footer_text;
  document.getElementById("heroKicker").textContent = content.hero_kicker;
  document.getElementById("heroTitle").textContent = content.hero_title;
  document.getElementById("heroDescription").textContent = content.hero_description;
  document.getElementById("featuresTitle").textContent = content.features_title;
  document.getElementById("featuresIntro").textContent = content.features_intro;
  document.getElementById("planTitle").textContent = content.plan_title;
  document.getElementById("planDescription").textContent = content.plan_description;
  document.getElementById("downloadTitle").textContent = content.download_title;
  document.getElementById("downloadDescription").textContent = content.download_description;
  document.getElementById("tutorialTitle").textContent = content.tutorial_title;
  document.getElementById("tutorialDescription").textContent = content.tutorial_description;
  document.getElementById("userManagementTitle").textContent =
    content.user_management_title;
  document.getElementById("userManagementDescription").textContent =
    content.user_management_description;
  document.getElementById("contactTitle").textContent = content.contact_title;
  document.getElementById("contactDescription").textContent = content.contact_description;
  document.getElementById("landingFooter").textContent = content.footer_text;

  const demo = document.getElementById("demoMedia");
  demo.replaceChildren();
  if (content.home_video_url) {
    const video = document.createElement("video");
    video.src = content.home_video_url;
    video.controls = true;
    video.autoplay = true;
    video.muted = true;
    video.loop = true;
    video.playsInline = true;
    video.preload = "metadata";
    video.setAttribute("aria-label", "Spider X app demonstration");
    demo.append(video);
    video.play().catch(() => {
      setMessage(
        document.getElementById("homeDemoMessage"),
        "Autoplay is blocked by this browser. Use Watch app demo to play the video.",
      );
    });
  } else {
    const play = document.createElement("span");
    play.className = "play-symbol";
    play.setAttribute("aria-hidden", "true");
    const title = document.createElement("strong");
    title.textContent = "APP WALKTHROUGH";
    const status = document.createElement("span");
    status.textContent = "Video coming soon";
    demo.append(play, title, status);
  }
  renderLandingFeatures(content.features);
  renderLandingTutorials(content.tutorials);
  renderLandingContacts(content.contacts);
  renderFooterContacts(content.contacts);
}

async function loadPlanCatalog() {
  const result = await api("/api/plans");
  if (!result.prices_usd || !Array.isArray(result.months)) {
    throw new Error("Plan prices were not returned.");
  }
  planCatalog = result;
  renderPlanPrices();
  updatePlanPrice();
}

async function loadPaymentSettings() {
  const result = await api("/api/payment-settings");
  paymentSettings = result.settings || {};
  paymentSettingsError = "";
  const select = document.getElementById("paymentMethod");
  select.replaceChildren();
  const methods = paymentSettings.payment_methods || [];
  for (const method of methods) {
    const option = document.createElement("option");
    option.value = method.id;
    option.textContent = method.label;
    select.append(option);
  }
  if (!methods.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "No payment methods available";
    select.append(option);
    select.disabled = true;
  } else {
    select.disabled = false;
  }
  renderPaymentInstructions();
}

async function loadLandingContent() {
  const result = await api("/api/landing-content");
  if (!result.content || !Array.isArray(result.content.features)
      || !Array.isArray(result.content.tutorials)) {
    throw new Error("Landing page content is unavailable.");
  }
  renderLandingContent(result.content);
}

function updatePlanPrice() {
  const price = document.getElementById("planPrice");
  if (!price) return;
  if (!planCatalog) {
    price.textContent = "Plan price: loading…";
    return;
  }
  const keyCount = Number(document.getElementById("planKeyCount").value);
  const months = Number(document.getElementById("planDuration").value);
  const amount = planCatalog.prices_usd[String(keyCount)]?.[String(months)];
  const selectedCount = document.querySelectorAll("#planCategories input:checked").length;
  price.textContent = amount
    ? `Plan price: ${formatPlanAmount(amount)} · Choose ${keyCount} category/categories (${selectedCount} selected).`
    : "Plan price: unavailable";
}

function updatePlanCategorySelection() {
  const keyCount = Number(document.getElementById("planKeyCount").value);
  const categories = [...document.querySelectorAll("#planCategories input")];

  if (keyCount === categories.length) {
    categories.forEach(input => {
      input.checked = true;
      input.disabled = true;
    });
    autoSelectedPlanCategories = true;
  } else {
    categories.forEach(input => {
      input.disabled = false;
    });
    if (autoSelectedPlanCategories) {
      categories.forEach(input => {
        input.checked = false;
      });
      autoSelectedPlanCategories = false;
    }

    const selected = categories.filter(input => input.checked);
    selected.slice(keyCount).forEach(input => {
      input.checked = false;
    });
    const selectedCount = categories.filter(input => input.checked).length;
    categories.forEach(input => {
      if (!input.checked) {
        input.disabled = selectedCount >= keyCount;
      }
    });
  }

  updatePlanPrice();
}

function renderPaymentInstructions() {
  const container = document.getElementById("paymentInstructions");
  if (!container) return;
  container.replaceChildren();
  if (paymentSettingsError) {
    const paragraph = document.createElement("p");
    paragraph.textContent = `Payment details could not be loaded: ${paymentSettingsError}`;
    container.append(paragraph);
    return;
  }
  const methodId = document.getElementById("paymentMethod").value;
  const method = (paymentSettings.payment_methods || [])
    .find(candidate => candidate.id === methodId);
  if (!method) {
    const paragraph = document.createElement("p");
    paragraph.textContent = "Payment methods are not configured yet. Contact the administrator.";
    container.append(paragraph);
    return;
  }
  const instructions = method.instructions;
  const paymentUrl = method.payment_url;
  const qrDataUrl = method.qr_url;

  if (method.logo_url) {
    const logo = document.createElement("img");
    logo.src = method.logo_url;
    logo.alt = `${method.label} logo`;
    logo.className = "payment-method-logo";
    container.append(logo);
  }
  if (instructions) {
    const paragraph = document.createElement("p");
    paragraph.textContent = instructions;
    container.append(paragraph);
  }
  if (paymentUrl) {
    const link = document.createElement("a");
    link.href = paymentUrl;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = `Open ${method.label} payment page`;
    container.append(link);
  }
  if (qrDataUrl) {
    const image = document.createElement("img");
    image.src = qrDataUrl;
    image.alt = `${method.label} payment QR`;
    image.className = "payment-qr";
    container.append(image);
  }
  if (!instructions && !paymentUrl && !qrDataUrl) {
    const paragraph = document.createElement("p");
    paragraph.textContent = "Payment instructions are not configured yet. Contact the administrator.";
    container.append(paragraph);
  }
}

function renderServiceKeys(keys, orders) {
  const table = document.getElementById("serviceKeysTable");
  table.replaceChildren();
  const activeKeys = keys.filter(serviceKey => serviceKey.status === "active");
  const activeOrderIds = new Set(activeKeys.map(serviceKey => serviceKey.order_id));
  const activeOrders = orders.filter(order => activeOrderIds.has(order.id));
  document.getElementById("activePlanSummary").textContent = activeOrders.length
    ? `Active plan(s): ${activeOrders.map(order =>
      `${order.key_count} key(s) · ${order.duration_months} month(s)`
    ).join(" | ")}`
    : "No active plan.";
  if (!activeKeys.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 4;
    cell.textContent = "No service keys yet. Approved plans will appear here.";
    row.append(cell);
    table.append(row);
    return;
  }

  const labels = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
  for (const serviceKey of activeKeys) {
    const row = document.createElement("tr");
    const categoryCell = document.createElement("td");
    categoryCell.textContent = labels[serviceKey.category] || serviceKey.category;
    const keyCell = document.createElement("td");
    keyCell.textContent = serviceKey.service_key;
    const expiryCell = document.createElement("td");
    expiryCell.textContent = new Date(serviceKey.expires_at).toLocaleString();
    const actionCell = document.createElement("td");
    const copyButton = document.createElement("button");
    copyButton.type = "button";
    copyButton.className = "copy-key-button";
    copyButton.textContent = "Copy";
    copyButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(serviceKey.service_key);
        setMessage(document.getElementById("accountMessage"), "Service key copied.", "success");
      } catch {
        setMessage(document.getElementById("accountMessage"), "Copy failed. Select and copy the key manually.", "error");
      }
    });
    actionCell.append(copyButton);
    row.append(categoryCell, keyCell, expiryCell, actionCell);
    table.append(row);
  }
}

function renderPlanOrders(orders) {
  const table = document.getElementById("planOrdersTable");
  table.replaceChildren();
  if (!orders.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.textContent = "No plan payments submitted.";
    row.append(cell);
    table.append(row);
    return;
  }

  const labels = { delivery: "Delivery", wicket: "Wicket", batsman: "Batsman" };
  for (const order of orders) {
    const row = document.createElement("tr");
    const planCell = document.createElement("td");
    planCell.textContent =
      `${order.key_count} key(s) · ${order.duration_months} month(s) · ${formatPlanAmount(order.amount_usd)}`;
    const categoriesCell = document.createElement("td");
    categoriesCell.textContent = (order.categories || [])
      .map(category => labels[category] || category).join(", ");
    const paymentCell = document.createElement("td");
    paymentCell.textContent =
      `${landingContent?.payment_methods?.find(method => method.id === order.payment_method)?.label
        || order.payment_method} · ${order.payment_reference}`;
    const statusCell = document.createElement("td");
    statusCell.textContent = order.status;
    const dateCell = document.createElement("td");
    dateCell.textContent = new Date(order.created_at).toLocaleString();
    row.append(planCell, categoriesCell, paymentCell, statusCell, dateCell);
    table.append(row);
  }
}

async function loadAccount() {
  const { account } = await api("/api/account");
  if (!account) throw new Error("Account details were not returned.");
  showAccountView(account);
  try {
    await loadPaymentSettings();
  } catch (error) {
    paymentSettingsError = error.message || "Unknown error";
    renderPaymentInstructions();
  }

  const claimToken = sessionStorage.getItem(DEVICE_CLAIM_KEY) || "";
  const claimPanel = document.getElementById("deviceClaimPanel");
  const claimMessage = document.getElementById("deviceClaimMessage");
  const claimButton = document.getElementById("claimDeviceButton");
  claimPanel.hidden = !claimToken;
  if (!claimToken) return;

  claimButton.disabled = true;
  setMessage(claimMessage, "Checking the pending device request…");
  try {
    const claim = await api("/api/account/device-claim", {
      method: "POST",
      body: JSON.stringify({ claim_token: claimToken }),
    });
    document.getElementById("deviceClaimMac").textContent = claim.device_mac;
    setMessage(
      claimMessage,
      `This claim expires ${new Date(claim.expires_at).toLocaleString()}.`,
    );
    claimButton.disabled = false;
  } catch (error) {
    sessionStorage.removeItem(DEVICE_CLAIM_KEY);
    claimPanel.hidden = true;
    setMessage(document.getElementById("accountMessage"), error.message, "error");
  }
}

function readImageAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result !== "string") {
        reject(new Error("Could not read the payment screenshot."));
        return;
      }
      resolve(reader.result);
    };
    reader.onerror = () => reject(new Error("Could not read the payment screenshot."));
    reader.readAsDataURL(file);
  });
}

async function submitPlanOrder(event) {
  event.preventDefault();
  const message = document.getElementById("planOrderMessage");
  const button = document.getElementById("submitPlanOrder");
  setMessage(message, "");
  const keyCount = Number(document.getElementById("planKeyCount").value);
  const months = Number(document.getElementById("planDuration").value);
  const categories = [...document.querySelectorAll("#planCategories input:checked")]
    .map(input => input.value);
  const paymentMethod = document.getElementById("paymentMethod").value;
  const paymentReference = document.getElementById("paymentReference").value.trim();
  const file = document.getElementById("paymentProof").files[0];

  if (!planCatalog) {
    setMessage(message, "Plan prices are not available. Please retry later.", "error");
    return;
  }
  if (categories.length !== keyCount || new Set(categories).size !== categories.length) {
    setMessage(message, `Select exactly ${keyCount} different service category/categories.`, "error");
    return;
  }
  if (!paymentReference || paymentReference.length > 128) {
    setMessage(message, "Enter a transaction ID or payment reference.", "error");
    return;
  }
  if (
    !file
    || !["image/jpeg", "image/png", "image/webp"].includes(file.type)
    || file.size > 3 * 1024 * 1024
  ) {
    setMessage(message, "Choose a JPEG, PNG, or WebP payment screenshot up to 3 MB.", "error");
    return;
  }
  const selectedMethod = (paymentSettings.payment_methods || [])
    .find(method => method.id === paymentMethod);
  const hasPaymentInstructions = Boolean(
    selectedMethod
    && (selectedMethod.instructions || selectedMethod.payment_url || selectedMethod.qr_url)
  );
  if (!hasPaymentInstructions) {
    setMessage(message, "Payment details are not configured for this method yet.", "error");
    return;
  }

  button.disabled = true;
  button.textContent = "SUBMITTING…";
  try {
    const paymentProof = await readImageAsDataUrl(file);
    await api("/api/account/plan-orders", {
      method: "POST",
      body: JSON.stringify({
        key_count: keyCount,
        duration_months: months,
        categories,
        payment_method: paymentMethod,
        payment_reference: paymentReference,
        payment_proof: paymentProof,
      }),
    });
    document.getElementById("planOrderForm").reset();
    updatePlanCategorySelection();
    renderPaymentInstructions();
    await loadAccount();
    setMessage(message, "Payment proof submitted. Your plan and keys activate after System Admin approval.", "success");
  } catch (error) {
    setMessage(message, error.message || "Payment request could not be submitted.", "error");
  } finally {
    button.disabled = false;
    button.textContent = "SUBMIT PAYMENT FOR REVIEW";
  }
}

async function login(event) {
  event.preventDefault();
  setMessage(loginMessage, "");
  if (!loginForm.checkValidity()) {
    loginForm.reportValidity();
    return;
  }

  loginButton.disabled = true;
  try {
    const result = await api("/api/auth/landing-login", {
      method: "POST",
      body: JSON.stringify({
        identifier: document.getElementById("landingIdentifier").value.trim(),
        password: document.getElementById("landingPassword").value,
      }),
    });
    if (result.login_type === "project_admin_download") {
      const expiresAt = Date.parse(result.expires_at);
      if (!result.download_token || !Number.isFinite(expiresAt)) {
        throw new Error("System Admin login did not return valid download-only access.");
      }
      landingToken = "";
      sessionStorage.removeItem(SESSION_KEY);
      projectAdminDownloadToken = result.download_token;
      projectAdminDownloadTokenExpiresAt = expiresAt;
      document.getElementById("landingPassword").value = "";
      showProjectAdminLandingView(result.user?.username);
      setMessage(
        projectAdminLandingMessage,
        "System Admin detected. Free download access expires in five minutes and works once.",
        "success",
      );
      hasProjectAdminDownloadAccess = true;
      setDownloadEnabled(Boolean(result.available));
      const sizeMb = result.size_bytes
        ? ` (${(result.size_bytes / (1024 * 1024)).toFixed(1)} MB)`
        : "";
      downloadStatus.textContent = `System Admin free download is ready${sizeMb}.`;
      downloadStatus.className = "message success";
      return;
    }
    if (!result.access_token || !result.user) {
      throw new Error("Login response did not include an account session.");
    }
    landingToken = result.access_token;
    sessionStorage.setItem(SESSION_KEY, landingToken);
    document.getElementById("landingPassword").value = "";
    await loadAccount();
    continuePendingAction();
  } catch (error) {
    if (error.status === 401) {
      landingToken = "";
      sessionStorage.removeItem(SESSION_KEY);
    }
    setMessage(loginMessage, error.message || "Login failed.", "error");
  } finally {
    loginButton.disabled = false;
  }
}

projectAdminDownloadCancel.addEventListener("click", async () => {
  projectAdminDownloadCancel.disabled = true;
  try {
    await api(
      "/api/download/project-admin-access",
      { method: "DELETE" },
      projectAdminDownloadToken,
    );
  } catch (error) {
    if (error.status !== 401) {
      setMessage(
        projectAdminLandingMessage,
        error.message || "Could not cancel download access.",
        "error",
      );
    }
  } finally {
    projectAdminDownloadToken = "";
    projectAdminDownloadTokenExpiresAt = 0;
    hasProjectAdminDownloadAccess = false;
    projectAdminDownloadCancel.disabled = false;
    showAuthMode("login");
    setMessage(loginMessage, "Download access cancelled. Sign in again when you need it.", "success");
    await refreshDownloadAccess();
  }
});

projectAdminDownloadNow.addEventListener("click", () => {
  if (!projectAdminDownloadToken) {
    showAuthMode("login");
    setMessage(loginMessage, "Sign in again with the System Admin credentials to get a new download token.");
    return;
  }
  scrollToSection("download");
  downloadLink.focus({ preventScroll: true });
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  setMessage(signupMessage, "");

  const fullName = document.getElementById("fullName").value.trim();
  const country = document.getElementById("country").value.trim();
  const city = document.getElementById("city").value.trim();
  const username = document.getElementById("username").value.trim();
  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("password").value;
  const confirmPassword = document.getElementById("confirmPassword").value;
  const userAgreement = document.getElementById("userAgreement").checked;

  if (!form.checkValidity()) {
    form.reportValidity();
    return;
  }
  if (password !== confirmPassword) {
    setMessage(signupMessage, "The two passwords do not match.", "error");
    return;
  }
  if (!userAgreement) {
    setMessage(signupMessage, "Please accept the user agreement to continue.", "error");
    return;
  }

  submit.disabled = true;
  submit.textContent = "CREATING ACCOUNT…";
  try {
    const result = await api("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        full_name: fullName,
        country,
        city,
        username,
        email,
        password,
        user_agreement: userAgreement,
      }),
    });
    if (result.status !== "ok") {
      throw new Error("Signup did not complete successfully.");
    }
    form.reset();
    document.getElementById("landingIdentifier").value = username;
    showAuthMode("login");
    setMessage(
      loginMessage,
      "Account created. Log in to continue.",
      "success",
    );
  } catch (error) {
    setMessage(
      signupMessage,
      error.message || "Signup could not be completed.",
      "error",
    );
  } finally {
    submit.disabled = false;
    submit.textContent = "SIGN UP";
  }
});

document.getElementById("showForgotPassword").addEventListener("click", () => {
  const identifier = document.getElementById("landingIdentifier").value.trim();
  document.getElementById("resetEmail").value =
    identifier.includes("@") ? identifier : "";
  setMessage(forgotPasswordMessage, "");
  showForgotPasswordView();
});

document.getElementById("backToLoginFromForgot").addEventListener("click", () => {
  showAuthMode("login");
});

forgotPasswordForm.addEventListener("submit", async event => {
  event.preventDefault();
  setMessage(forgotPasswordMessage, "");
  if (!forgotPasswordForm.checkValidity()) {
    forgotPasswordForm.reportValidity();
    return;
  }
  const button = document.getElementById("sendResetCodeButton");
  button.disabled = true;
  try {
    const result = await api(
      "/api/auth/password-reset/request",
      {
        method: "POST",
        body: JSON.stringify({
          email: document.getElementById("resetEmail").value.trim(),
        }),
      },
      "",
    );
    if (typeof result.challenge_token !== "string" || !result.challenge_token) {
      throw new Error("The reset request did not return a confirmation challenge.");
    }
    passwordResetChallengeToken = result.challenge_token;
    document.getElementById("resetEmail").value = "";
    showPasswordResetView();
    setMessage(passwordResetMessage, result.message, "success");
  } catch (error) {
    setMessage(
      forgotPasswordMessage,
      error.message || "Could not request a password reset.",
      "error",
    );
  } finally {
    button.disabled = false;
  }
});

document.getElementById("backToLoginFromReset").addEventListener("click", () => {
  passwordResetChallengeToken = "";
  resetPasswordResetForm();
  showAuthMode("login");
});

passwordResetForm.addEventListener("submit", async event => {
  event.preventDefault();
  setMessage(passwordResetMessage, "");
  if (!passwordResetForm.checkValidity()) {
    passwordResetForm.reportValidity();
    return;
  }
  const newPassword = document.getElementById("resetNewPassword").value;
  const confirmPassword = document.getElementById("resetConfirmPassword").value;
  if (newPassword !== confirmPassword) {
    setMessage(passwordResetMessage, "The two passwords do not match.", "error");
    return;
  }
  if (!passwordResetChallengeToken) {
    setMessage(passwordResetMessage, "Request a new reset code and try again.", "error");
    return;
  }
  const button = document.getElementById("completePasswordResetButton");
  button.disabled = true;
  try {
    await api(
      "/api/auth/password-reset/complete",
      {
        method: "POST",
        body: JSON.stringify({
          challenge_token: passwordResetChallengeToken,
          confirmation_code: resetConfirmationCode.value.trim(),
          new_password: newPassword,
        }),
      },
      "",
    );
    passwordResetChallengeToken = "";
    resetPasswordResetForm();
    showAuthMode("login");
    setMessage(
      loginMessage,
      "Password reset successfully. Log in with your new password.",
      "success",
    );
  } catch (error) {
    setMessage(
      passwordResetMessage,
      error.message || "Could not reset the password.",
      "error",
    );
  } finally {
    button.disabled = false;
  }
});

resendResetConfirmation.addEventListener("click", async () => {
  setMessage(passwordResetMessage, "");
  resendResetConfirmation.disabled = true;
  try {
    const result = await api(
      "/api/auth/password-reset/resend-code",
      {
        method: "POST",
        body: JSON.stringify({
          challenge_token: passwordResetChallengeToken,
        }),
      },
      "",
    );
    setMessage(passwordResetMessage, result.message, "success");
  } catch (error) {
    setMessage(
      passwordResetMessage,
      error.message || "Could not resend the confirmation code.",
      "error",
    );
  } finally {
    resendResetConfirmation.disabled = false;
  }
});

loginForm.addEventListener("submit", login);
document.getElementById("planOrderForm").addEventListener("submit", submitPlanOrder);
document.getElementById("planKeyCount").addEventListener("change", updatePlanCategorySelection);
document.getElementById("planDuration").addEventListener("change", updatePlanPrice);
document.getElementById("planCategories").addEventListener("change", updatePlanCategorySelection);
document.getElementById("paymentMethod").addEventListener("change", renderPaymentInstructions);
document.getElementById("planCards").addEventListener("click", event => {
  const buyButton = event.target.closest(".plan-card-buy");
  if (!buyButton || buyButton.disabled) return;

  const card = buyButton.closest(".plan-card");
  const selectedMonth = card.querySelector(".plan-duration-option input:checked");
  if (!selectedMonth) return;

  const keyCount = document.getElementById("planKeyCount");
  const duration = document.getElementById("planDuration");
  keyCount.value = buyButton.dataset.keyCount;
  duration.value = selectedMonth.value;
  updatePlanCategorySelection();
  updatePlanPrice();

  if (!landingToken) {
    promptSignup("plan", "buy a service plan");
    return;
  }
  scrollToSection("user-management");
  document.getElementById("paymentMethod").scrollIntoView({
    behavior: "smooth",
    block: "center",
  });
});
document.getElementById("downloadPlanButton").addEventListener("click", () => {
  if (!landingToken) {
    promptSignup("plan", "buy a service plan");
    return;
  }
  continuePendingActionForPlan();
});

function continuePendingActionForPlan() {
  document.getElementById("planOrderForm").scrollIntoView({
    behavior: "smooth",
    block: "center",
  });
  document.getElementById("planKeyCount").focus({ preventScroll: true });
}

document.getElementById("landingUserButton").addEventListener("click", () => {
  loadAccount().catch(error => {
    setMessage(
      document.getElementById("accountMessage"),
      error.message || "Unable to load account details.",
      "error",
    );
  });
});

const primaryNav = document.querySelector(".primary-nav");
const primaryNavToggle = document.getElementById("primaryNavToggle");
const primaryNavLinks = document.getElementById("primaryNavLinks");

function setPrimaryNavOpen(open) {
  primaryNav.classList.toggle("is-open", open);
  primaryNavToggle.setAttribute("aria-expanded", String(open));
  primaryNavToggle.setAttribute(
    "aria-label",
    open ? "Close main navigation" : "Open main navigation",
  );
}

primaryNavToggle.addEventListener("click", () => {
  setPrimaryNavOpen(primaryNavToggle.getAttribute("aria-expanded") !== "true");
});

document.querySelector(".site-header").addEventListener("click", event => {
  if (!suspendedMainContent) return;
  if (!(event.target instanceof Element) || !event.target.closest("a, button")) return;
  closeDemoPlayer(false);
}, true);

primaryNavLinks.querySelectorAll("a").forEach(link => {
  link.addEventListener("click", () => setPrimaryNavOpen(false));
});

document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    if (suspendedMainContent) closeDemoPlayer();
    setPrimaryNavOpen(false);
  }
});

window.addEventListener("resize", () => {
  if (window.innerWidth > 760) setPrimaryNavOpen(false);
});

document.querySelectorAll("[data-auth-view]").forEach(button => {
  button.addEventListener("click", () => {
    showAuthMode(button.dataset.authView);
    scrollToSection("user-management");
  });
});

document.getElementById("watchDemoButton").addEventListener("click", playDemoVideo);

document.getElementById("tutorialGrid").addEventListener("click", event => {
  const button = event.target.closest("[data-tutorial-open]");
  if (!button) return;
  const step = button.dataset.tutorialOpen;
  const detail = document.getElementById(`tutorialDetail-${step}`);
  if (!landingToken) {
    promptSignup(`tutorial:${step}`, "access the tutorial");
  } else if (detail.hidden) {
    openTutorialStep(step);
  } else {
    detail.hidden = true;
    button.textContent = "Open this tutorial step";
    button.setAttribute("aria-expanded", "false");
  }
});

function openContact(button) {
  const url = button.dataset.contactUrl;
  if (!url) return;
  if (url.startsWith("mailto:") || url.startsWith("tel:")) {
    window.location.href = url;
  } else {
    window.open(url, "_blank", "noopener,noreferrer");
  }
}

const POLICY_TITLES = {
  terms_of_use_text: "Terms of Use",
  privacy_policy_text: "Privacy Policy",
  refund_policy_text: "Refund / Payment Policy",
};
const policyDialog = document.getElementById("policyDialog");

document.querySelectorAll("[data-policy]").forEach(button => {
  button.addEventListener("click", () => {
    const policyKey = button.dataset.policy;
    document.getElementById("policyDialogTitle").textContent =
      POLICY_TITLES[policyKey] || "Policy";
    document.getElementById("policyDialogContent").textContent =
      landingContent?.[policyKey] || "Policy content is temporarily unavailable.";
    policyDialog.showModal();
  });
});

document.getElementById("closePolicyDialog").addEventListener("click", () => {
  policyDialog.close();
});
policyDialog.addEventListener("click", event => {
  if (event.target === policyDialog) policyDialog.close();
});

document.getElementById("contactGrid").addEventListener("click", event => {
  const button = event.target.closest("[data-contact-action]");
  if (!button || button.disabled) return;
  const channel = button.dataset.contactAction;
  if (!landingToken) {
    promptSignup(`contact:${channel}`, "use the contact options");
    return;
  }
  openContact(button);
});

document.getElementById("claimDeviceButton").addEventListener("click", async event => {
  const button = event.currentTarget;
  const claimMessage = document.getElementById("deviceClaimMessage");
  const claimToken = sessionStorage.getItem(DEVICE_CLAIM_KEY) || "";
  if (!claimToken) return;
  button.disabled = true;
  try {
    const result = await api("/api/account/device-claim/consume", {
      method: "POST",
      body: JSON.stringify({ claim_token: claimToken }),
    });
    sessionStorage.removeItem(DEVICE_CLAIM_KEY);
    setMessage(
      document.getElementById("accountMessage"),
      `Device ${result.device_mac} added. Sign in to the app on this device to continue.`,
      "success",
    );
    await loadAccount();
  } catch (error) {
    setMessage(claimMessage, error.message || "Device could not be added.", "error");
    button.disabled = false;
  }
});

document.getElementById("deleteDeviceButton").addEventListener("click", async event => {
  const button = event.currentTarget;
  if (button.dataset.protected === "true") {
    setMessage(
      document.getElementById("accountMessage"),
      "A registered device is required while an active plan or service key is active.",
      "error",
    );
    return;
  }
  if (!window.confirm(
    "Delete the registered device? The current app device will be signed out."
  )) return;
  button.disabled = true;
  try {
    await api("/api/account/device", { method: "DELETE" });
    setMessage(
      document.getElementById("accountMessage"),
      "Registered device deleted. The next consented app login will register its device.",
      "success",
    );
    await loadAccount();
  } catch (error) {
    setMessage(
      document.getElementById("accountMessage"),
      error.message || "Device could not be deleted.",
      "error",
    );
  } finally {
    button.disabled = false;
  }
});

document.getElementById("needDeviceApproval").addEventListener("click", () => {
  const section = document.getElementById("activeDevicesSection");
  section.scrollIntoView({ behavior: "smooth", block: "start" });
  section.classList.remove("device-section-highlight");
  void section.offsetWidth;
  section.classList.add("device-section-highlight");
});

document.getElementById("landingLogout").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (error) {
    if (error.status !== 401) {
      setMessage(document.getElementById("accountMessage"), error.message, "error");
    }
  } finally {
    landingToken = "";
    sessionStorage.removeItem(SESSION_KEY);
    showAuthMode("signup");
    refreshDownloadAccess();
  }
});

loadPlanCatalog().catch(error => {
  document.getElementById("planCards").replaceChildren();
  document.getElementById("planPricesStatus").textContent =
    error.message || "Could not load plan prices.";
  document.getElementById("planPricesStatus").classList.add("error");
});

loadLandingContent().catch(error => {
  document.getElementById("planPricesStatus").textContent =
    error.message || "Could not load landing page content.";
  document.getElementById("planPricesStatus").classList.add("error");
});

downloadLink.addEventListener("click", async event => {
  event.preventDefault();
  if (downloadInProgress) return;
  if (
    projectAdminDownloadToken
    && Date.now() >= projectAdminDownloadTokenExpiresAt
  ) {
    projectAdminDownloadToken = "";
    projectAdminDownloadTokenExpiresAt = 0;
    hasProjectAdminDownloadAccess = false;
    showAuthMode("login");
    setMessage(loginMessage, "Download access expired. Please sign in again.", "error");
    return;
  }
  const accessToken = projectAdminDownloadToken || landingToken;
  if (!accessToken) {
    promptSignup("download", "download the Windows app");
    return;
  }
  if (!installerAvailable) {
    await refreshDownloadAccess();
    if (!hasActiveServiceKey && !hasProjectAdminDownloadAccess) {
      scrollToSection("plan");
    }
    return;
  }

  downloadInProgress = true;
  downloadLink.setAttribute("aria-disabled", "true");
  downloadStatus.textContent = "Preparing download…";
  downloadStatus.className = "message";
  let projectAdminTokenUsed = false;
  try {
    const response = await fetch("/download", {
      cache: "no-store",
      headers: { Authorization: `Bearer ${accessToken}` },
    });
    if (!response.ok) {
      let message = `Download failed (${response.status}).`;
      try {
        const body = await response.json();
        if (body.detail) message = body.detail;
      } catch {
        // Keep the HTTP status message when the server does not return JSON.
      }
      if (response.status === 401) {
        if (projectAdminDownloadToken) {
          projectAdminTokenUsed = true;
          projectAdminDownloadToken = "";
          projectAdminDownloadTokenExpiresAt = 0;
          hasProjectAdminDownloadAccess = false;
          showAuthMode("login");
          setMessage(loginMessage, "Download access expired or was already used. Please sign in again.", "error");
        } else {
          landingToken = "";
          sessionStorage.removeItem(SESSION_KEY);
          promptSignup("download", "download the Windows app");
        }
        return;
      }
      if (response.status === 403 || response.status === 503) {
        await refreshDownloadAccess();
      }
      throw new Error(message);
    }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = "DarkMullingSystemSetup.exe";
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 60000);
    projectAdminTokenUsed = Boolean(projectAdminDownloadToken);
    if (projectAdminTokenUsed) {
      projectAdminDownloadToken = "";
      projectAdminDownloadTokenExpiresAt = 0;
      hasProjectAdminDownloadAccess = false;
      showProjectAdminLandingView(projectAdminLandingIdentity.textContent);
      setMessage(projectAdminLandingMessage, "One-time access was used. Sign in again for another download.", "success");
    }
    downloadStatus.textContent = "Download started.";
    downloadStatus.className = "message success";
  } catch (error) {
    downloadStatus.textContent = error.message || "Download failed.";
    downloadStatus.className = "message error";
  } finally {
    downloadInProgress = false;
    if (projectAdminTokenUsed && landingToken) {
      await refreshDownloadAccess();
      downloadStatus.textContent = "Download started.";
      downloadStatus.className = "message success";
    } else {
      setDownloadEnabled(projectAdminTokenUsed ? false : installerAvailable);
    }
  }
});

if (openForgotPassword) {
  showForgotPasswordView();
  refreshDownloadAccess();
} else if (landingToken) {
  loadAccount().catch(error => {
    landingToken = "";
    sessionStorage.removeItem(SESSION_KEY);
    showAuthMode(claimFromUrl ? "login" : "signup");
    setMessage(loginMessage, error.message || "Please log in again.", "error");
    refreshDownloadAccess();
  });
} else {
  showAuthMode(claimFromUrl ? "login" : "signup");
  refreshDownloadAccess();
}
