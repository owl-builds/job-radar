/* ==========================================================================
   Universal AI Job Radar — Widescreen Client Application
   ========================================================================== */

let PRESETS = {};
let MODELS = {};
let LLM_CATALOG = {
  gemini: {
    label: "Google Gemini (бесплатно)",
    default_base_url: "",
    default_model: "gemini-3.5-flash-lite",
    models: ["gemini-3.5-flash-lite", "gemini-3.5-flash"],
    default_api_key_env: "GEMINI_API_KEY",
    requires_key: true,
    key_url: "https://aistudio.google.com/apikey",
    key_link_text: "получить бесплатный ключ Google AI Studio ↗",
  },
  mistral: {
    label: "Mistral AI",
    default_base_url: "https://api.mistral.ai/v1",
    default_model: "mistral-medium-latest",
    models: ["mistral-large-latest", "mistral-medium-latest", "mistral-small-latest", "open-mistral-nemo"],
    default_api_key_env: "MISTRAL_API_KEY",
    requires_key: true,
    key_url: "https://console.mistral.ai/api-keys",
    key_link_text: "получить ключ Mistral La Plateforme ↗",
  },
  groq: {
    label: "Groq",
    default_base_url: "https://api.groq.com/openai/v1",
    default_model: "llama-3.1-8b-instant",
    models: ["llama-3.1-8b-instant", "qwen/qwen3-32b"],
    default_api_key_env: "GROQ_API_KEY",
    requires_key: true,
    key_url: "https://console.groq.com/keys",
    key_link_text: "получить бесплатный ключ Groq Console ↗",
  },
  openrouter: {
    label: "OpenRouter",
    default_base_url: "https://openrouter.ai/api/v1",
    default_model: "google/gemini-2.5-flash",
    models: [
      "google/gemini-2.5-flash",
      "meta-llama/llama-3.3-70b-instruct:free",
      "deepseek/deepseek-chat-v3-0324:free",
    ],
    default_api_key_env: "OPENROUTER_API_KEY",
    requires_key: true,
    key_url: "https://openrouter.ai/keys",
    key_link_text: "получить ключ OpenRouter ↗",
  },
  openai: {
    label: "OpenAI",
    default_base_url: "https://api.openai.com/v1",
    default_model: "gpt-4o-mini",
    models: ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"],
    default_api_key_env: "OPENAI_API_KEY",
    requires_key: true,
    key_url: "https://platform.openai.com/api-keys",
    key_link_text: "получить ключ OpenAI Platform ↗",
  },
  deepseek: {
    label: "DeepSeek",
    default_base_url: "https://api.deepseek.com/v1",
    default_model: "deepseek-chat",
    models: ["deepseek-chat", "deepseek-reasoner"],
    default_api_key_env: "DEEPSEEK_API_KEY",
    requires_key: true,
    key_url: "https://platform.deepseek.com/api_keys",
    key_link_text: "получить ключ DeepSeek Platform ↗",
  },
    ollama: {
      label: "Ollama (локально)",
      default_base_url: "http://localhost:11434/v1",
      default_model: "qwen2.5:7b",
      models: ["qwen2.5:7b", "llama3.1:8b", "gemma3:4b"],
      default_api_key_env: "OLLAMA_API_KEY",
      requires_key: false,
      key_url: "",
      key_link_text: "локальный или кастомный endpoint (ключ при необходимости)",
    },
    custom: {
      label: "Свой OpenAI-compatible",
      default_base_url: "",
      default_model: "",
      models: [],
      default_api_key_env: "LLM_API_KEY",
      requires_key: false,
      key_url: "",
      key_link_text: "локальный или кастомный endpoint (ключ при необходимости)",
    },
};
const LLM_PROVIDER_ORDER = ["gemini", "mistral", "groq", "openrouter", "openai", "deepseek", "ollama", "custom"];

let uiMode = "simple";
let profilesList = [];
let profileNamesMap = {};
let vacProfileFilterMode = "__current__";
let vacCustomMinScore = null;
let waitingSimpleSearchRun = false;

let llmProviders = [];
let llmCardSeq = 1;
let llmTestStates = {};
let llmRevealedKeys = {};
let llmLiveModels = {};
let llmModelsLoading = {};
let sessionDeadProviders = {};
let SOURCES = [];
let DEFAULT_TZ = Math.round(-new Date().getTimezoneOffset() / 60);
let extraLists = { must_have: [], nice_to_have: [], deal_breakers: [], tg_keywords: [] };
let currentFacts = {
  confirmed_skills: [],
  confirmed_domains: [],
  experience_breakdown: [],
  not_claimed_domains: [],
  projects_brief: [],
};
let currentSuggestedEdits = [];
let appliedEditIndexes = new Set();
let currentImprovedResumeMd = "";
let selectedResumeFile = null;
let aiSetupPollTimer = null;
let tgDiscoveryPollTimer = null;
let lastLogCount = 0;
let pollTimer = null;
let wasRunning = false;
let lastRunWasDry = null;

// Состояние вкладки Вакансий (Master–Detail Split-View)
let vacMode = "";
let vacStatusFilter = "new";
let vacAuditFilter = "passed";
let vacSort = "urgent";
let vacItemsCache = [];
let vacCountsCache = {};
let vacFunnelSummaryCache = { new: 0, applied: 0, interview: 0, offer: 0, in_progress: 0, archive: 0 };
let vacSchedulerInfoCache = { configured: false, next_run: "" };
let vacSearchTimer = null;
let profileMinScore = 65;
let profileStrictPrecheck = false;
let lastSavedProfileId = "";
let selectedVacancyKey = "";
let onboardingStep = 1;
let onboardingOpen = false;
let onboardingDismissed = false;
let onboardingResumeFile = null;
let simpleTriageAnimateNext = false;

const SIMPLE_FUNNEL_DEFS = [
  { key: "new", label: "✨ Новые" },
  { key: "applied", label: "✅ Откликнулся" },
  { key: "in_progress", label: "💬 В работе" },
  { key: "archive", label: "📁 Архив" },
];

// Состояние автосохранения редактируемого сопроводительного письма
let letterAutosaveTimer = null;
let pendingLetterSaveState = null;

// Состояние боковой шторки (для улучшений резюме во вкладке 2)
let drawerCloseTimer = null;
let activeDrawerCleanup = null;

const CHECKLIST_TOOLTIP_LABEL = "📋 Есть вопросы/условия в отклике";

const FUNNEL_DEFS = [
  { key: "all", label: "Подходящие" },
  { key: "new", label: "Новые" },
  { key: "saved", label: "Интересно" },
  { key: "applied", label: "Откликнулся" },
  { key: "interview", label: "Диалог" },
  { key: "offer", label: "Оффер" },
  { key: "rejected", label: "Отказ" },
  { key: "irrelevant", label: "Мимо" },
];

const STATUS_LABEL_MAP = {
  new: "Новая",
  saved: "⭐ Интересно",
  applied: "✅ Откликнулся",
  interview: "💬 Диалог",
  offer: "🎉 Оффер",
  rejected: "❌ Отказ",
  irrelevant: "🚫 Мимо",
};

const STATUS_MINI_ICON = {
  saved: "⭐",
  applied: "✅",
  interview: "💬",
  offer: "🎉",
  rejected: "❌",
  irrelevant: "🚫",
};

const IRRELEVANT_PRESETS = [
  "Не мой стек",
  "Условия",
  "Язык / требования",
  "Душный отклик / микроменеджмент",
  "Звонки / продажи",
  "Другое",
];

const LEARNING_SCOPE_LABELS = {
  all: "Всё",
  scoring: "Скоринг",
  audit: "Аудит",
  letter: "Письма",
};

const LEARNING_ORIGIN_META = {
  manual: { label: "вручную", cls: "origin-manual", title: "Добавлено пользователем вручную" },
  auto_reflection: { label: "авто", cls: "origin-auto", title: "Выведено авто-рефлексией по истории решений" },
  letter_diff: { label: "из письма", cls: "origin-letter", title: "Выучено из эталонного письма пользователя" },
  mentor_critique: { label: "разбор AI", cls: "origin-critique", title: "Усвоено из разбора ошибок от AI-наставника" },
};

let learningRulesCache = [];
let letterExamplesCache = [];
let unreflectedFeedbackCount = 0;
let autoReflectionThreshold = 5;
let currentExcludedProjects = [];
let currentCompanyBlacklist = [];
let rescorePollTimer = null;

const EDIT_FIELD_MAP = {
  about: { id: "bio", type: "text" },
  projects_bank: { id: "projects_bank", type: "text" },
  queries: { id: "queries", type: "list" },
  fulltext_queries: { id: "fulltext_queries", type: "list" },
  title_exclude: { id: "stop_words_title", type: "list" },
  custom_instructions: { id: "custom_instructions", type: "text" },
  allowed_office_cities: { id: "allowed_office_cities", type: "list" },
  min_score: { id: "min_score", type: "number" },
};

const $ = (id) => document.getElementById(id);

function toast(msg, opts = null) {
  const t = $("toast");
  if (!t) return;
  t.textContent = "";
  const span = document.createElement("span");
  span.textContent = String(msg || "");
  t.appendChild(span);

  const hasAction = Boolean(opts && opts.actionLabel && typeof opts.onAction === "function");
  if (hasAction) {
    const actBtn = document.createElement("button");
    actBtn.type = "button";
    actBtn.className = "toast-undo-btn";
    actBtn.textContent = String(opts.actionLabel);
    actBtn.addEventListener("click", () => {
      clearTimeout(window._tt);
      t.classList.add("hidden");
      opts.onAction();
    });
    t.appendChild(actBtn);
  }
  t.classList.remove("hidden");
  clearTimeout(window._tt);
  const dur = (opts && Number(opts.durationMs)) ? Number(opts.durationMs) : (hasAction ? 5000 : 3400);
  window._tt = setTimeout(() => t.classList.add("hidden"), dur);
}

function appendLocalLog(msg) {
  const box = $("logBox");
  if (!box) return;
  box.textContent = box.textContent ? `${box.textContent}\n${msg}` : msg;
  box.scrollTop = box.scrollHeight;
}

window.onerror = function (message, source, lineno, colno) {
  appendLocalLog(`[JS ERR] ${message} (${lineno}:${colno})`);
  return false;
};

window.addEventListener("unhandledrejection", (ev) => {
  const reason = ev && ev.reason ? (ev.reason.message || String(ev.reason)) : "Unknown promise rejection";
  appendLocalLog(`[JS ERR] Unhandled rejection: ${reason}`);
});

async function postJson(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

function loadStoredPref(key, fallback) {
  try {
    const val = window.localStorage ? window.localStorage.getItem(key) : null;
    return val || fallback;
  } catch (_) {
    return fallback;
  }
}

function saveStoredPref(key, val) {
  try {
    if (window.localStorage) window.localStorage.setItem(key, String(val));
  } catch (_) {}
}

/* ==========================================================================
   Боковая шторка (Slide-over Drawer — используется для улучшений резюме)
   ========================================================================== */

function openDrawer({ title, subtitle = "", headerActionsNode = null, contentNode = null, onClose = null }) {
  const overlay = $("sideDrawerOverlay");
  const drawer = $("sideDrawer");
  const titleEl = $("sideDrawerTitle");
  const subEl = $("sideDrawerSubtitle");
  const actionsEl = $("sideDrawerHeaderActions");
  const bodyEl = $("sideDrawerBody");
  if (!overlay || !drawer || !bodyEl) return;

  if (drawerCloseTimer) {
    clearTimeout(drawerCloseTimer);
    drawerCloseTimer = null;
  }
  if (typeof activeDrawerCleanup === "function") {
    const prevCleanup = activeDrawerCleanup;
    activeDrawerCleanup = null;
    prevCleanup();
  }

  titleEl.textContent = title || "";
  if (subtitle) {
    subEl.textContent = subtitle;
    subEl.classList.remove("hidden");
  } else {
    subEl.textContent = "";
    subEl.classList.add("hidden");
  }

  actionsEl.textContent = "";
  if (headerActionsNode) actionsEl.appendChild(headerActionsNode);

  bodyEl.textContent = "";
  if (contentNode) bodyEl.appendChild(contentNode);
  bodyEl.scrollTop = 0;
  activeDrawerCleanup = typeof onClose === "function" ? onClose : null;

  overlay.classList.remove("hidden");
  drawer.classList.remove("hidden");
  overlay.setAttribute("aria-hidden", "false");
  document.body.classList.add("drawer-open");

  requestAnimationFrame(() => {
    overlay.classList.add("is-open");
    drawer.classList.add("is-open");
  });
}

function closeDrawer() {
  const overlay = $("sideDrawerOverlay");
  const drawer = $("sideDrawer");
  const bodyEl = $("sideDrawerBody");
  const actionsEl = $("sideDrawerHeaderActions");
  if (!overlay || !drawer) return;
  if (drawer.classList.contains("hidden") && !drawer.classList.contains("is-open")) return;

  overlay.classList.remove("is-open");
  drawer.classList.remove("is-open");
  overlay.setAttribute("aria-hidden", "true");
  document.body.classList.remove("drawer-open");

  if (drawerCloseTimer) clearTimeout(drawerCloseTimer);
  drawerCloseTimer = setTimeout(() => {
    drawerCloseTimer = null;
    if (typeof activeDrawerCleanup === "function") {
      const fn = activeDrawerCleanup;
      activeDrawerCleanup = null;
      fn();
    }
    if (bodyEl) bodyEl.textContent = "";
    if (actionsEl) actionsEl.textContent = "";
    overlay.classList.add("hidden");
    drawer.classList.add("hidden");
  }, 240);
}

function closeVacActionsMenu() {
  const menu = $("vacActionsMenu");
  if (menu && menu.open) menu.open = false;
}

function closeSimpleFiltersPopover() {
  const pop = $("simpleFiltersPopover");
  if (pop && pop.open) pop.open = false;
}

function closeAllSimpleMoreMenus(exceptNode = null) {
  document.querySelectorAll("details.simple-more-menu[open]").forEach((m) => {
    if (m !== exceptNode) m.open = false;
  });
}

function bindGlobalUiEvents() {
  const overlay = $("sideDrawerOverlay");
  if (overlay) overlay.addEventListener("click", closeDrawer);

  document.addEventListener("click", (ev) => {
    const menu = $("vacActionsMenu");
    if (menu && menu.open && ev.target && !menu.contains(ev.target)) {
      menu.open = false;
    }
    const sfPop = $("simpleFiltersPopover");
    if (sfPop && sfPop.open && ev.target && !sfPop.contains(ev.target)) {
      sfPop.open = false;
    }
    document.querySelectorAll("details.simple-more-menu[open]").forEach((m) => {
      if (ev.target && !m.contains(ev.target)) m.open = false;
    });
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      const drawer = $("sideDrawer");
      if (drawer && !drawer.classList.contains("hidden")) {
        closeDrawer();
        return;
      }
      closeVacActionsMenu();
      closeSimpleFiltersPopover();
      closeAllSimpleMoreMenus();
      return;
    }

    // Клавиатурное переключение вакансий в Split-View (ArrowUp / ArrowDown)
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      const vacsSec = $("t-vacs");
      const drawer = $("sideDrawer");
      if (!vacsSec || vacsSec.classList.contains("hidden")) return;
      if (drawer && !drawer.classList.contains("hidden")) return;
      const tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (ev.target && ev.target.isContentEditable)) {
        return;
      }
      if (!vacItemsCache.length) return;
      ev.preventDefault();
      stepVacancySelection(ev.key === "ArrowDown" ? 1 : -1);
    }
  });
}

/* ==========================================================================
   Навигация по вкладкам и переключатель Простой / Расширенный режим
   ========================================================================== */

function activateTab(tabName) {
  flushPendingLetterAutosave();
  if (onboardingOpen) {
    onboardingOpen = false;
    const wiz = $("simpleOnboardingWizard");
    if (wiz) wiz.classList.add("hidden");
  }
  document.querySelectorAll(".tab").forEach((b) => {
    const isTarget = b.dataset.t === tabName;
    b.classList.toggle("active", isTarget);
    b.setAttribute("aria-selected", isTarget ? "true" : "false");
  });
  ["conn", "prof", "src", "vacs"].forEach((t) => {
    const el = $(`t-${t}`);
    if (el) el.classList.toggle("hidden", t !== tabName);
  });
  const saveBar = $("saveActionsBar");
  if (saveBar) saveBar.classList.toggle("hidden", tabName === "vacs");
  if (tabName === "vacs") loadVacancies(false);
}

function bindTabs() {
  document.querySelectorAll(".tab").forEach((b) => {
    b.addEventListener("click", () => {
      const saveBar = $("saveActionsBar");
      if (saveBar) saveBar.classList.toggle("hidden", b.dataset.t === "vacs");
      activateTab(b.dataset.t);
    });
  });
}

function setUiMode(mode, persist = true) {
  const prevMode = uiMode;
  uiMode = mode === "advanced" ? "advanced" : "simple";
  document.body.classList.toggle("ui-simple", uiMode === "simple");
  document.body.classList.toggle("ui-advanced", uiMode === "advanced");
  const sBtn = $("uiModeSimpleBtn");
  const aBtn = $("uiModeAdvancedBtn");
  if (sBtn) sBtn.classList.toggle("active", uiMode === "simple");
  if (aBtn) aBtn.classList.toggle("active", uiMode === "advanced");
  if (persist) saveStoredPref("jobradar_ui_mode", uiMode);

  let needReloadVacs = false;
  if (uiMode === "simple") {
    closeVacActionsMenu();
    syncSimpleInputsFromAdvanced();
    applyDeadProviderStatuses(sessionDeadProviders);
    const activeTabBtn = document.querySelector(".tab.active");
    if (activeTabBtn && activeTabBtn.dataset.t === "src") {
      activateTab("prof");
    }
    if (vacStatusFilter === "all" || vacStatusFilter === "saved") {
      vacStatusFilter = "new";
      needReloadVacs = true;
    } else if (vacStatusFilter === "interview" || vacStatusFilter === "offer") {
      vacStatusFilter = "in_progress";
      needReloadVacs = true;
    } else if (vacStatusFilter === "rejected" || vacStatusFilter === "irrelevant") {
      vacStatusFilter = "archive";
      needReloadVacs = true;
    }
  } else {
    closeSimpleFiltersPopover();
    closeAllSimpleMoreMenus();
    if (onboardingOpen) {
      onboardingOpen = false;
      const wiz = $("simpleOnboardingWizard");
      if (wiz) wiz.classList.add("hidden");
      const activeTabBtn = document.querySelector(".tab.active");
      activateTab(activeTabBtn ? activeTabBtn.dataset.t : "vacs");
    }
    syncAdvancedFromSimpleInputs();
    renderLlmProviders();
    if (vacStatusFilter === "in_progress") {
      vacStatusFilter = "interview";
      needReloadVacs = true;
    } else if (vacStatusFilter === "archive") {
      vacStatusFilter = "irrelevant";
      needReloadVacs = true;
    }
  }

  if (prevMode !== uiMode && typeof renderFunnelBar === "function") {
    renderFunnelBar(vacCountsCache);
    syncSimpleFilterControls();
    const vacSec = $("t-vacs");
    if (vacSec && !vacSec.classList.contains("hidden")) {
      if (needReloadVacs) loadVacancies(false);
      else renderVacanciesWorkspace(vacItemsCache);
    }
  }
}

/* ==========================================================================
   3-шаговый дружелюбный онбординг первого запуска (Простой режим)
   ========================================================================== */

function hasConfiguredLlmKey() {
  if (Array.isArray(llmProviders) && llmProviders.some((p) => p && p.enabled && (String(p.api_key || "").trim() || p.provider === "ollama" || p.provider === "custom"))) {
    return true;
  }
  const sk = $("simple_gemini_key");
  return Boolean(sk && sk.value.trim());
}

function hasConfiguredResumeProfile() {
  const bio = ($("bio") && $("bio").value.trim()) || "";
  const queries = ($("queries") && $("queries").value.trim()) || "";
  const skills = (currentFacts && Array.isArray(currentFacts.confirmed_skills)) ? currentFacts.confirmed_skills : [];
  return bio.length >= 40 || (queries.length >= 3 && skills.length > 0);
}

function buildHumanWhoWeSeekSummary(targetBodyEl) {
  if (!targetBodyEl) return false;
  targetBodyEl.textContent = "";
  const profName = ($("profile_name") && $("profile_name").value.trim()) || "";
  const isRemote = Boolean($("remote_only") && $("remote_only").checked);
  const cities = ($("allowed_office_cities") && $("allowed_office_cities").value.trim()) || "";
  const formatText = isRemote
    ? (cities ? `Удалённо (или ${cities})` : "Только удалённая работа")
    : (cities ? `Удалённо и офис (${cities})` : "Удалённо / любой формат");

  const skillsRaw = (currentFacts && Array.isArray(currentFacts.confirmed_skills) && currentFacts.confirmed_skills.length)
    ? currentFacts.confirmed_skills
    : (($("queries") && $("queries").value.trim()) ? $("queries").value.split(",").map((x) => x.trim()).filter(Boolean) : []);
  const topSkills = skillsRaw.slice(0, 8);

  const contacts = [];
  if ($("email") && $("email").value.trim()) contacts.push($("email").value.trim());
  if ($("telegram_contact") && $("telegram_contact").value.trim()) contacts.push($("telegram_contact").value.trim());
  if ($("portfolio_url") && $("portfolio_url").value.trim()) contacts.push($("portfolio_url").value.trim());

  if (!profName && !topSkills.length && !contacts.length) return false;

  const mkItem = (lbl, contentNode, isFull = false) => {
    const wrap = document.createElement("div");
    wrap.className = "onb-sum-item" + (isFull ? " full" : "");
    const l = document.createElement("span");
    l.className = "onb-sum-lbl";
    l.textContent = lbl;
    wrap.appendChild(l);
    wrap.appendChild(contentNode);
    targetBodyEl.appendChild(wrap);
  };

  const roleVal = document.createElement("div");
  roleVal.className = "onb-sum-val";
  roleVal.textContent = profName || "Направление определится из резюме";
  mkItem("💼 Профессия", roleVal);

  const fmtVal = document.createElement("div");
  fmtVal.className = "onb-sum-val";
  fmtVal.textContent = formatText;
  mkItem("🌍 Формат работы", fmtVal);

  if (topSkills.length) {
    const tags = document.createElement("div");
    tags.className = "onb-tag-list";
    for (const sk of topSkills) {
      const sp = document.createElement("span");
      sp.className = "onb-tag";
      sp.textContent = String(sk).slice(0, 42);
      tags.appendChild(sp);
    }
    mkItem("🧩 Ключевые навыки и роли", tags, true);
  }

  if (contacts.length) {
    const cVal = document.createElement("div");
    cVal.className = "onb-sum-val";
    cVal.textContent = contacts.join(" · ");
    mkItem("📬 Контакты для откликов", cVal, true);
  }
  return true;
}

function refreshOnboardingVisualState() {
  const hasKey = hasConfiguredLlmKey();
  const hasResume = hasConfiguredResumeProfile();

  const b1 = $("onbStepBadge1");
  const b2 = $("onbStepBadge2");
  const t1 = $("onbStepTab1");
  const t2 = $("onbStepTab2");
  if (t1) t1.classList.toggle("is-done", hasKey);
  if (b1) b1.textContent = hasKey ? "✓" : "1";
  if (t2) t2.classList.toggle("is-done", hasResume);
  if (b2) b2.textContent = hasResume ? "✓" : "2";

  const onbKeyEl = $("onbGeminiKey");
  const simKeyEl = $("simple_gemini_key");
  if (onbKeyEl && simKeyEl && !onbKeyEl.value && simKeyEl.value) {
    onbKeyEl.value = simKeyEl.value;
  }

  const onbSumCard = $("onbSummaryCard");
  const onbSumBody = $("onbSummaryBody");
  if (onbSumCard && onbSumBody) {
    const populated = buildHumanWhoWeSeekSummary(onbSumBody);
    onbSumCard.classList.toggle("hidden", !populated);
  }

  const profSumCard = $("simpleProfileSummaryCard");
  const profSumBody = $("simpleProfileSummaryBody");
  if (profSumCard && profSumBody) {
    const populated = buildHumanWhoWeSeekSummary(profSumBody);
    profSumCard.classList.toggle("hidden", !populated);
  }

  const pills = $("onbChecklistPills");
  if (pills) {
    pills.textContent = "";
    const items = [
      { ok: hasKey, okTxt: "✅ ИИ подключён", warnTxt: "⚠️ Нужен ключ ИИ (Шаг 1)" },
      { ok: hasResume, okTxt: "✅ Резюме разобрано", warnTxt: "⚠️ Загрузите резюме (Шаг 2)" },
    ];
    for (const it of items) {
      const sp = document.createElement("span");
      sp.className = "onb-ready-pill " + (it.ok ? "is-ok" : "is-warn");
      sp.textContent = it.ok ? it.okTxt : it.warnTxt;
      pills.appendChild(sp);
    }
  }
}

function setOnboardingStep(step) {
  onboardingStep = Math.max(1, Math.min(3, Number(step) || 1));
  for (let i = 1; i <= 3; i++) {
    const p = $(`onbPanel${i}`);
    const tab = $(`onbStepTab${i}`);
    if (p) p.classList.toggle("hidden", i !== onboardingStep);
    if (tab) tab.classList.toggle("active", i === onboardingStep);
  }
  refreshOnboardingVisualState();
}

function openOnboardingWizard(step = null) {
  const wiz = $("simpleOnboardingWizard");
  if (!wiz) return;
  if (uiMode !== "simple") setUiMode("simple", false);
  onboardingOpen = true;
  ["conn", "prof", "src", "vacs"].forEach((t) => {
    const el = $(`t-${t}`);
    if (el) el.classList.add("hidden");
  });
  wiz.classList.remove("hidden");
  const targetStep = step || (!hasConfiguredLlmKey() ? 1 : (!hasConfiguredResumeProfile() ? 2 : 3));
  setOnboardingStep(targetStep);
}

function closeOnboardingWizard(goToVacs = false) {
  onboardingOpen = false;
  onboardingDismissed = true;
  const wiz = $("simpleOnboardingWizard");
  if (wiz) wiz.classList.add("hidden");
  if (goToVacs) {
    activateTab("vacs");
  } else {
    activateTab(hasConfiguredLlmKey() ? "vacs" : "conn");
  }
}

async function checkOnboardingGeminiKey() {
  const keyInput = $("onbGeminiKey");
  const btn = $("onbCheckKeyBtn");
  const fb = $("onbKeyFeedback");
  const rawKey = keyInput ? keyInput.value.trim() : "";
  if (!rawKey) {
    if (fb) {
      fb.className = "onb-feedback is-err";
      fb.textContent = "Вставьте ключ Google Gemini в поле выше (начинается на AIza...).";
      fb.classList.remove("hidden");
    }
    if (keyInput) keyInput.focus();
    return;
  }
  if ($("simple_gemini_key")) $("simple_gemini_key").value = rawKey;
  if ($("onbTgToken") && $("onbTgToken").value.trim() && $("simple_tg_token")) {
    $("simple_tg_token").value = $("onbTgToken").value.trim();
  }
  if ($("onbTgChatId") && $("onbTgChatId").value.trim() && $("simple_tg_chat_id")) {
    $("simple_tg_chat_id").value = $("onbTgChatId").value.trim();
  }
  syncAdvancedFromSimpleInputs();

  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Проверяю...";
  }
  if (fb) {
    fb.className = "onb-feedback is-pending";
    fb.textContent = "Проверяю подключение к Google Gemini...";
    fb.classList.remove("hidden");
  }

  try {
    const saved = await saveSettings(false);
    if (!saved || !saved.ok) throw new Error("Не удалось сохранить ключ.");
    const res = await postJson("/api/test-all", {
      gemini_key: rawKey,
      mistral_key: $("simple_mistral_key") ? $("simple_mistral_key").value.trim() : "",
      groq_key: $("simple_groq_key") ? $("simple_groq_key").value.trim() : "",
      telegram_bot_token: $("telegram_bot_token") ? $("telegram_bot_token").value.trim() : "",
      telegram_chat_id: $("telegram_chat_id") ? $("telegram_chat_id").value.trim() : "",
    });
    const gem = (res.results && res.results.gemini) || { status: "error", message: "Не удалось проверить ключ" };
    if (gem.status === "ok") {
      if (fb) {
        fb.className = "onb-feedback is-ok";
        fb.textContent = "✅ Ключ проверен и работает! Можно переходить к Шагу 2.";
      }
      setSimpleStatusPill("statusSimpleGemini", "ok", "🟢 Работает", gem.message || "");
      refreshOnboardingVisualState();
      toast("✅ Google Gemini подключён!");
    } else {
      if (fb) {
        fb.className = "onb-feedback is-err";
        fb.textContent = `❌ Не подошёл ключ: ${gem.message || "проверьте, полностью ли скопирован ключ"}`;
      }
    }
  } catch (e) {
    if (fb) {
      fb.className = "onb-feedback is-err";
      fb.textContent = `❌ Ошибка проверки: ${e.message}`;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "✅ Проверить ключ";
    }
  }
}

function bindOnboardingEvents() {
  const zone = $("onbResumeDropzone");
  const fileIn = $("onbResumeFileInput");
  const titleEl = $("onbDropTitle");
  const subEl = $("onbDropSub");
  const parseBtn = $("onbParseResumeBtn");
  const onbKey = $("onbGeminiKey");

  if (onbKey) {
    onbKey.addEventListener("input", () => {
      if ($("simple_gemini_key")) $("simple_gemini_key").value = onbKey.value;
      upsertSimpleProviderKey("gemini", onbKey.value);
      refreshOnboardingVisualState();
    });
  }

  const pickFile = (file) => {
    if (!file) return;
    onboardingResumeFile = file;
    selectedResumeFile = file;
    syncResumeDropzoneUI(file);
    if (titleEl) titleEl.textContent = `📄 Выбран файл: ${file.name}`;
    if (subEl) subEl.textContent = `${formatFileSize(file.size)} · нажмите кнопку ниже для авторазбора`;
    if (parseBtn) parseBtn.classList.remove("hidden");
  };

  if (zone && fileIn) {
    zone.addEventListener("click", (ev) => {
      if (ev.target && ev.target.closest("button")) return;
      fileIn.click();
    });
    zone.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        fileIn.click();
      }
    });
    fileIn.addEventListener("change", () => {
      if (fileIn.files && fileIn.files[0]) pickFile(fileIn.files[0]);
    });
    zone.addEventListener("dragover", (ev) => {
      ev.preventDefault();
      zone.classList.add("is-dragover");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("is-dragover"));
    zone.addEventListener("drop", (ev) => {
      ev.preventDefault();
      zone.classList.remove("is-dragover");
      const f = ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0];
      if (f) pickFile(f);
    });
  }
}

async function runOnboardingResumeParse(ev) {
  if (ev) ev.stopPropagation();
  const btn = $("onbParseResumeBtn");
  const prog = $("onbParseProgress");
  const stEl = $("onbParseStage");
  const pctEl = $("onbParsePct");
  const fillEl = $("onbParseFill");

  if (!hasConfiguredLlmKey()) {
    toast("Сначала подключите ключ Google Gemini на Шаге 1.");
    setOnboardingStep(1);
    return;
  }
  if (!onboardingResumeFile && !selectedResumeFile) {
    toast("Выберите файл резюме (PDF или DOCX).");
    return;
  }
  if (btn) btn.disabled = true;
  if (prog) prog.classList.remove("hidden");
  if (stEl) stEl.textContent = "Читаю ваше резюме и выделяю навыки...";
  if (pctEl) pctEl.textContent = "25%";
  if (fillEl) fillEl.style.width = "25%";

  const ok = await new Promise((resolve) => {
    window._afterAiSetupResolve = resolve;
    runAiSetup().catch(() => {
      window._afterAiSetupResolve = null;
      resolve(false);
    });
  });

  if (btn) btn.disabled = false;
  if (ok) {
    if (stEl) stEl.textContent = "✅ Резюме разобрано! Проверьте карточку «Вот кого ищем» ниже.";
    if (pctEl) pctEl.textContent = "100%";
    if (fillEl) fillEl.style.width = "100%";
    refreshOnboardingVisualState();
    toast("✅ Резюме разобрано и профиль готов!");
  } else {
    if (stEl) stEl.textContent = "⚠️ Не удалось разобрать резюме — проверьте ключ ИИ на Шаге 1.";
    if (pctEl) pctEl.textContent = "0%";
    if (fillEl) fillEl.style.width = "0%";
  }
}

async function runOnboardingFirstSearch() {
  const btn = $("onbStartSearchBtn");
  const prog = $("onbSearchProgress");
  const statusEl = $("onbSearchStatusText");
  if (!hasConfiguredLlmKey()) {
    toast("Сначала подключите ключ ИИ на Шаге 1.");
    setOnboardingStep(1);
    return;
  }
  if (btn) btn.disabled = true;
  if (prog) prog.classList.remove("hidden");
  if (statusEl) statusEl.textContent = "Собираю свежие вакансии и проверяю их через ИИ...";

  try {
    waitingSimpleSearchRun = true;
    await runRadar(false, null, null, false);
  } catch (e) {
    waitingSimpleSearchRun = false;
    if (statusEl) statusEl.textContent = "Ошибка запуска: " + e.message;
    if (btn) btn.disabled = false;
  }
}

/* ==========================================================================
   Drag & Drop загрузка резюме
   ========================================================================== */

function formatFileSize(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} Б`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} КБ`;
  return `${(n / (1024 * 1024)).toFixed(2)} МБ`;
}

function syncResumeDropzoneUI(file) {
  const zone = $("resumeDropzone");
  const emptyEl = $("resumeDropEmpty");
  const selEl = $("resumeDropSelected");
  const nameEl = $("resumeFileName");
  const metaEl = $("resumeFileMeta");
  if (!zone || !emptyEl || !selEl) return;

  if (file) {
    nameEl.textContent = file.name || "resume";
    const ext = (file.name && file.name.includes(".")) ? file.name.split(".").pop().toUpperCase() : "FILE";
    metaEl.textContent = `${ext} · ${formatFileSize(file.size)} · готов к AI-разбору`;
    emptyEl.classList.add("hidden");
    selEl.classList.remove("hidden");
    zone.classList.add("has-file");
  } else {
    nameEl.textContent = "";
    metaEl.textContent = "";
    selEl.classList.add("hidden");
    emptyEl.classList.remove("hidden");
    zone.classList.remove("has-file");
  }
}

function setSelectedResumeFile(file) {
  if (!file) {
    clearResumeFile();
    return;
  }
  const lowName = String(file.name || "").toLowerCase();
  if (!/\.(pdf|md|txt)$/.test(lowName)) {
    toast("Поддерживаются только файлы .pdf, .md и .txt.");
    return;
  }
  selectedResumeFile = file;
  const inp = $("resumeFile");
  if (inp && typeof DataTransfer !== "undefined") {
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      inp.files = dt.files;
    } catch (_) {}
  }
  syncResumeDropzoneUI(file);
}

function clearResumeFile(ev) {
  if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
  selectedResumeFile = null;
  const inp = $("resumeFile");
  if (inp) inp.value = "";
  syncResumeDropzoneUI(null);
}

function bindResumeDropzone() {
  const zone = $("resumeDropzone");
  const inp = $("resumeFile");
  if (!zone || !inp) return;

  zone.addEventListener("click", (ev) => {
    if (ev.target && ev.target.closest("#clearResumeFileBtn")) return;
    inp.click();
  });

  zone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      if (ev.target && ev.target.closest("#clearResumeFileBtn")) return;
      ev.preventDefault();
      inp.click();
    }
  });

  inp.addEventListener("change", () => {
    const file = inp.files && inp.files[0];
    selectedResumeFile = file || null;
    syncResumeDropzoneUI(selectedResumeFile);
  });

  ["dragenter", "dragover"].forEach((evName) => {
    zone.addEventListener(evName, (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      zone.classList.add("is-dragover");
    });
  });

  ["dragleave", "dragend"].forEach((evName) => {
    zone.addEventListener(evName, (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      zone.classList.remove("is-dragover");
    });
  });

  zone.addEventListener("drop", (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    zone.classList.remove("is-dragover");
    const files = ev.dataTransfer && ev.dataTransfer.files;
    if (files && files.length > 0) setSelectedResumeFile(files[0]);
  });
}

/* ==========================================================================
   Вкладка 1: Ключи LLM, статусы мёртвых ключей (401/402) и Telegram
   ========================================================================== */

function inferProviderKindJs(provider, baseUrl) {
  const low = String(provider || "").trim().toLowerCase();
  if (LLM_CATALOG[low]) return low;
  if (low.includes("gemini")) return "gemini";
  const u = String(baseUrl || "").trim().toLowerCase();
  if (u.includes("mistral.ai") || low.includes("mistral")) return "mistral";
  if (u.includes("groq.com") || low.includes("groq")) return "groq";
  if (u.includes("openrouter.ai") || low.includes("openrouter")) return "openrouter";
  if (u.includes("deepseek.com") || low.includes("deepseek")) return "deepseek";
  if (u.includes("api.openai.com") || low === "openai") return "openai";
  if (u.includes("11434") || u.includes("ollama") || low.includes("ollama")) return "ollama";
  return "custom";
}

function getProviderMeta(providerKey) {
  const key = inferProviderKindJs(providerKey, "");
  return LLM_CATALOG[key] || LLM_CATALOG.custom;
}

function setSimpleStatusPill(id, state, text, title = "") {
  const el = $(id);
  if (!el) return;
  el.className = "simple-status-pill" + (state ? ` is-${state}` : "");
  el.textContent = text;
  if (title) el.title = title;
  else el.removeAttribute("title");
  const card = el.closest(".simple-key-card");
  if (card) card.classList.toggle("is-dead", state === "err");
}

function applyDeadProviderStatuses(deadMap) {
  sessionDeadProviders = (deadMap && typeof deadMap === "object") ? deadMap : {};
  const simplePairs = [
    ["gemini", "statusSimpleGemini", "simple_gemini_key"],
    ["mistral", "statusSimpleMistral", "simple_mistral_key"],
    ["groq", "statusSimpleGroq", "simple_groq_key"],
  ];
  for (const [kind, pillId, inputId] of simplePairs) {
    const info = sessionDeadProviders[kind];
    const inp = $(inputId);
    const hasKey = Boolean(inp && inp.value.trim());
    if (info && hasKey) {
      const shortLbl = info.code === "402" ? "🔴 Нет подписки (402)" : `🔴 Неверный ключ (${info.code || "401"})`;
      setSimpleStatusPill(pillId, "err", shortLbl, `Ключ пропущен до конца сессии: ${info.reason || ""}`);
    }
  }
  renderLlmProviders();
}

async function refreshDeadProviderStatuses() {
  try {
    const pid = encodeURIComponent(($("profile_id") && $("profile_id").value) || lastSavedProfileId || "");
    const r = await fetch(`/api/state?profile_id=${pid}`);
    if (!r.ok) return;
    const d = await r.json();
    if (d && d.dead_providers) {
      applyDeadProviderStatuses(d.dead_providers);
    }
  } catch (_) {}
}

function syncSimpleInputsFromAdvanced() {
  const findKey = (kind) => {
    const card = llmProviders.find((c) => c.provider === kind);
    return card ? String(card.api_key || "") : "";
  };
  if ($("simple_gemini_key")) $("simple_gemini_key").value = findKey("gemini");
  if ($("simple_mistral_key")) $("simple_mistral_key").value = findKey("mistral");
  if ($("simple_groq_key")) $("simple_groq_key").value = findKey("groq");
  if ($("simple_tg_token") && $("telegram_bot_token")) {
    $("simple_tg_token").value = $("telegram_bot_token").value;
  }
  if ($("simple_tg_chat_id") && $("telegram_chat_id")) {
    $("simple_tg_chat_id").value = $("telegram_chat_id").value;
  }
}

function upsertSimpleProviderKey(kind, rawKey) {
  const clean = String(rawKey || "").trim();
  const existingIdx = llmProviders.findIndex((c) => c.provider === kind);
  if (existingIdx >= 0) {
    llmProviders[existingIdx].api_key = clean;
    if (clean) llmProviders[existingIdx].enabled = true;
  } else if (clean) {
    const meta = getProviderMeta(kind);
    const card = makeLlmCardObj(
      {
        provider: kind,
        model: meta.default_model || "",
        api_key_env: meta.default_api_key_env || "",
        api_key: clean,
        base_url: kind === "gemini" ? "" : (meta.default_base_url || ""),
        enabled: true,
      },
      llmProviders.length
    );
    if (kind === "gemini") llmProviders.unshift(card);
    else if (kind === "mistral" && llmProviders.length >= 1 && llmProviders[0].provider === "gemini") {
      llmProviders.splice(1, 0, card);
    } else {
      llmProviders.push(card);
    }
  }
  reassignLlmIdsAndEnvs();
}

function syncAdvancedFromSimpleInputs() {
  if ($("simple_gemini_key")) upsertSimpleProviderKey("gemini", $("simple_gemini_key").value);
  if ($("simple_mistral_key")) upsertSimpleProviderKey("mistral", $("simple_mistral_key").value);
  if ($("simple_groq_key")) upsertSimpleProviderKey("groq", $("simple_groq_key").value);
  if ($("simple_tg_token") && $("telegram_bot_token")) {
    $("telegram_bot_token").value = $("simple_tg_token").value.trim();
  }
  if ($("simple_tg_chat_id") && $("telegram_chat_id")) {
    $("telegram_chat_id").value = $("simple_tg_chat_id").value.trim();
  }
}

function bindSimpleInputsSync() {
  const mapSimple = [
    ["simple_gemini_key", "gemini", "statusSimpleGemini"],
    ["simple_mistral_key", "mistral", "statusSimpleMistral"],
    ["simple_groq_key", "groq", "statusSimpleGroq"],
  ];
  for (const [id, kind, pillId] of mapSimple) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener("input", () => {
      delete sessionDeadProviders[kind];
      setSimpleStatusPill(pillId, "", "Изменён");
      syncAdvancedFromSimpleInputs();
    });
  }
  const sTok = $("simple_tg_token");
  if (sTok) {
    sTok.addEventListener("input", () => {
      if ($("telegram_bot_token")) $("telegram_bot_token").value = sTok.value.trim();
    });
  }
  const sCid = $("simple_tg_chat_id");
  if (sCid) {
    sCid.addEventListener("input", () => {
      if ($("telegram_chat_id")) $("telegram_chat_id").value = sCid.value.trim();
    });
  }
  const aTok = $("telegram_bot_token");
  if (aTok) {
    aTok.addEventListener("input", () => {
      if ($("simple_tg_token")) $("simple_tg_token").value = aTok.value.trim();
    });
  }
  const aCid = $("telegram_chat_id");
  if (aCid) {
    aCid.addEventListener("input", () => {
      if ($("simple_tg_chat_id")) $("simple_tg_chat_id").value = aCid.value.trim();
    });
  }
}

async function testAllConnections() {
  const btn = $("checkAllBtn");
  const summaryBox = $("checkAllSummary");
  if (btn) btn.disabled = true;
  syncAdvancedFromSimpleInputs();

  setSimpleStatusPill("statusSimpleGemini", "pending", "Проверяю...");
  setSimpleStatusPill("statusSimpleMistral", "pending", "Проверяю...");
  setSimpleStatusPill("statusSimpleGroq", "pending", "Проверяю...");
  setSimpleStatusPill("statusSimpleTelegram", "pending", "Проверяю...");

  const saved = await saveSettings(false);
  if (!saved || !saved.ok) {
    if (btn) btn.disabled = false;
    return;
  }

  try {
    const res = await postJson("/api/test-all", {
      gemini_key: $("simple_gemini_key") ? $("simple_gemini_key").value.trim() : "",
      mistral_key: $("simple_mistral_key") ? $("simple_mistral_key").value.trim() : "",
      groq_key: $("simple_groq_key") ? $("simple_groq_key").value.trim() : "",
      telegram_bot_token: $("telegram_bot_token").value.trim(),
      telegram_chat_id: $("telegram_chat_id").value.trim(),
    });
    const mapPill = [
      ["gemini", "statusSimpleGemini", "Google Gemini"],
      ["mistral", "statusSimpleMistral", "Mistral AI"],
      ["groq", "statusSimpleGroq", "Groq"],
      ["telegram", "statusSimpleTelegram", "Telegram"],
    ];
    if (summaryBox) {
      summaryBox.textContent = "";
      summaryBox.classList.remove("hidden");
    }
    let anyLlmOk = false;
    for (const [key, pillId, label] of mapPill) {
      const item = (res.results && res.results[key]) || { status: "skipped", message: "Не указан" };
      if (item.status === "ok") {
        if (key !== "telegram") {
          anyLlmOk = true;
          delete sessionDeadProviders[key];
        }
        setSimpleStatusPill(pillId, "ok", "🟢 Работает", item.message || "");
        if (key === "telegram" && item.chat_id && $("telegram_chat_id") && !$("telegram_chat_id").value.trim()) {
          $("telegram_chat_id").value = item.chat_id;
          if ($("simple_tg_chat_id")) $("simple_tg_chat_id").value = item.chat_id;
        }
      } else if (item.status === "error") {
        const msg = String(item.message || "");
        const errShort = msg.includes("402")
          ? "🔴 Ошибка 402 (подписка)"
          : (msg.includes("401") || msg.toLowerCase().includes("неверный") ? "🔴 Неверный ключ" : "🔴 Ошибка");
        setSimpleStatusPill(pillId, "err", errShort, msg);
      } else {
        setSimpleStatusPill(pillId, "", "⚪ Не заполнен");
      }
      if (summaryBox) {
        const row = document.createElement("div");
        const icon = item.status === "ok" ? "🟢" : (item.status === "error" ? "🔴" : "⚪");
        row.textContent = `${icon} ${label}: ${item.message || ""}`;
        summaryBox.appendChild(row);
      }
    }
    await refreshDeadProviderStatuses();
    if (anyLlmOk) {
      toast("Ключи сохранены и проверены — можно переходить к профилю или вакансиям.");
    } else {
      toast("Внимание: ни один ключ ИИ не прошёл проверку.");
    }
  } catch (e) {
    toast("Ошибка проверки: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function reassignLlmIdsAndEnvs() {
  const defaultEnvOwners = {};
  for (const k of LLM_PROVIDER_ORDER) {
    const meta = LLM_CATALOG[k];
    if (meta && meta.default_api_key_env) defaultEnvOwners[meta.default_api_key_env] = k;
  }
  const used = new Set();
  llmProviders.forEach((card, idx) => {
    card.id = idx === 0 ? "primary" : `backup_${idx}`;
    const meta = getProviderMeta(card.provider);
    let envName = String(card.api_key_env || "").trim().toUpperCase().replace(/[^A-Z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
    if (envName) {
      const baseEnv = envName.replace(/_\d+$/, "");
      if (defaultEnvOwners[baseEnv] && defaultEnvOwners[baseEnv] !== card.provider) {
        envName = "";
      }
    }
    if (!envName || used.has(envName)) {
      const baseEnv = meta.default_api_key_env || "LLM_API_KEY";
      envName = baseEnv;
      let n = 2;
      while (used.has(envName)) {
        envName = `${baseEnv}_${n}`;
        n++;
      }
    }
    used.add(envName);
    card.api_key_env = envName;
  });
}

function makeLlmCardObj(raw, idx) {
  const provider = inferProviderKindJs(raw && (raw.provider || raw.provider_label), raw && raw.base_url);
  const meta = getProviderMeta(provider);
  return {
    _uid: `llm_${llmCardSeq++}`,
    id: (raw && raw.id) || (idx === 0 ? "primary" : `backup_${idx}`),
    provider,
    model: (raw && raw.model) ? String(raw.model) : (meta.default_model || ""),
    api_key_env: (raw && raw.api_key_env) ? String(raw.api_key_env) : (meta.default_api_key_env || "LLM_API_KEY"),
    api_key: (raw && raw.api_key) ? String(raw.api_key) : "",
    base_url: provider === "gemini" ? "" : ((raw && raw.base_url) ? String(raw.base_url) : (meta.default_base_url || "")),
    enabled: raw && raw.enabled !== undefined ? Boolean(raw.enabled) : true,
  };
}

function addLlmProvider() {
  const usedKinds = new Set(llmProviders.map((c) => c.provider));
  let nextKind = "groq";
  if (usedKinds.has("groq") && !usedKinds.has("openrouter")) nextKind = "openrouter";
  else if (usedKinds.has("groq") && usedKinds.has("openrouter")) nextKind = "gemini";
  const card = makeLlmCardObj({ provider: nextKind, api_key: "" }, llmProviders.length);
  llmProviders.push(card);
  reassignLlmIdsAndEnvs();
  renderLlmProviders(card._uid);
}

function cloneLlmProvider(idx) {
  const src = llmProviders[idx];
  if (!src) return;
  const copy = makeLlmCardObj({
    provider: src.provider,
    model: src.model,
    base_url: src.base_url,
    api_key_env: "",
    api_key: "",
    enabled: true,
  }, llmProviders.length);
  llmProviders.splice(idx + 1, 0, copy);
  reassignLlmIdsAndEnvs();
  renderLlmProviders(copy._uid);
  toast(`Карточка «${getProviderMeta(src.provider).label}» клонирована.`);
}

function moveLlmProvider(idx, delta) {
  const target = idx + delta;
  if (target < 0 || target >= llmProviders.length) return;
  const tmp = llmProviders[idx];
  llmProviders[idx] = llmProviders[target];
  llmProviders[target] = tmp;
  reassignLlmIdsAndEnvs();
  renderLlmProviders();
}

function removeLlmProvider(idx) {
  if (llmProviders.length <= 1) return;
  const removed = llmProviders.splice(idx, 1)[0];
  if (removed) {
    delete llmTestStates[removed._uid];
    delete llmRevealedKeys[removed._uid];
    delete llmLiveModels[removed._uid];
    delete llmModelsLoading[removed._uid];
  }
  reassignLlmIdsAndEnvs();
  renderLlmProviders();
}

async function fetchCardLiveModels(idx) {
  const card = llmProviders[idx];
  if (!card) return;
  llmModelsLoading[card._uid] = true;
  renderLlmProviders();
  try {
    const res = await postJson("/api/llm-models", {
      provider: card.provider,
      api_key: card.api_key,
      base_url: card.base_url,
      api_key_env: card.api_key_env,
    });
    const list = Array.isArray(res && res.models) ? res.models : [];
    if (list.length) {
      llmLiveModels[card._uid] = list;
      if (!card.model || !card.model.trim()) card.model = list[0];
      toast(`Загружено доступных моделей: ${list.length}`);
    } else {
      toast("Не удалось получить список моделей — проверь API-ключ.");
    }
  } catch (e) {
    toast("Ошибка загрузки моделей: " + (e.message || String(e)));
  } finally {
    delete llmModelsLoading[card._uid];
    renderLlmProviders();
    await pollLogs();
  }
}

async function testLlmProvider(idx) {
  const card = llmProviders[idx];
  if (!card) return;
  llmTestStates[card._uid] = { status: "pending", text: "⏳ Проверяю подключение..." };
  renderLlmProviders();
  let autoSwitched = false;
  try {
    const res = await postJson("/api/test-llm", {
      provider: card.provider,
      model: card.model,
      api_key: card.api_key,
      base_url: card.base_url,
      api_key_env: card.api_key_env,
    });
    if (res && res.ok) {
      delete sessionDeadProviders[card.provider];
      delete sessionDeadProviders[card.id];
      const ms = Number(res.latency_ms || 0);
      if (res.auto_switched_model) {
        autoSwitched = true;
        card.model = String(res.auto_switched_model);
        if (Array.isArray(res.live_models) && res.live_models.length) {
          llmLiveModels[card._uid] = res.live_models;
        }
        llmTestStates[card._uid] = {
          status: "ok",
          text: `✅ Работает (${ms} мс) · модель: ${card.model}`,
        };
      } else {
        llmTestStates[card._uid] = {
          status: "ok",
          text: `✅ Подключено за ${ms} мс (${card.model})`,
        };
      }
      toast(`✅ ${getProviderMeta(card.provider).label} работает (${ms} мс)`);
    } else {
      const errText = (res && res.error) || "Ошибка подключения.";
      llmTestStates[card._uid] = {
        status: "err",
        text: `❌ ${errText}`,
        title: errText,
      };
      toast(`❌ ${errText}`);
    }
  } catch (e) {
    const errText = e.message || String(e);
    llmTestStates[card._uid] = {
      status: "err",
      text: `❌ ${errText}`,
      title: errText,
    };
    toast(`❌ Ошибка проверки: ${errText}`);
  }
  await refreshDeadProviderStatuses();
  renderLlmProviders();
  if (autoSwitched) await saveSettings(false);
  else await pollLogs();
}

function renderLlmProviders(focusKeyUid = "") {
  const container = $("llmProvidersList");
  if (!container) return;
  container.textContent = "";
  if (!llmProviders.length) {
    llmProviders.push(makeLlmCardObj({ provider: "gemini" }, 0));
    reassignLlmIdsAndEnvs();
  }

  let focusInput = null;
  llmProviders.forEach((card, idx) => {
    const meta = getProviderMeta(card.provider);
    const liveList = Array.isArray(llmLiveModels[card._uid]) && llmLiveModels[card._uid].length
      ? llmLiveModels[card._uid]
      : null;
    const modelsList = liveList || (Array.isArray(meta.models) ? meta.models : []);
    const deadInfo = sessionDeadProviders[card.id] || sessionDeadProviders[card.provider] || null;
    const testSt = llmTestStates[card._uid] || (deadInfo && card.api_key
      ? {
          status: "err",
          text: `❌ Пропущен до конца сессии (${deadInfo.code}): ${deadInfo.reason}`,
          title: "Ключ вернул 401/402 и автоматически пропускается роутером без задержек",
        }
      : null);
    const isRevealed = Boolean(llmRevealedKeys[card._uid]);
    const isLoadingModels = Boolean(llmModelsLoading[card._uid]);

    const el = document.createElement("div");
    el.className = "llm-card"
      + (idx === 0 ? " is-primary" : "")
      + (!card.enabled ? " is-disabled" : "")
      + (testSt && testSt.status === "err" ? " is-dead" : "");
    el.dataset.llmUid = card._uid;

    const head = document.createElement("div");
    head.className = "llm-card-head";

    const titleWrap = document.createElement("div");
    titleWrap.className = "llm-card-title";
    const roleBadge = document.createElement("span");
    roleBadge.className = "llm-role-badge " + (idx === 0 ? "llm-role-primary" : "llm-role-backup");
    roleBadge.textContent = idx === 0 ? "#1 Основной LLM" : `#${idx + 1} Резервный LLM`;
    titleWrap.appendChild(roleBadge);

    const enLbl = document.createElement("label");
    enLbl.className = "chk";
    enLbl.style.fontSize = "12px";
    const enCb = document.createElement("input");
    enCb.type = "checkbox";
    enCb.checked = Boolean(card.enabled);
    enCb.addEventListener("change", () => {
      card.enabled = Boolean(enCb.checked);
      el.classList.toggle("is-disabled", !card.enabled);
    });
    enLbl.appendChild(enCb);
    enLbl.appendChild(document.createTextNode("Вкл."));
    titleWrap.appendChild(enLbl);
    head.appendChild(titleWrap);

    const tools = document.createElement("div");
    tools.className = "llm-card-tools";

    const upBtn = document.createElement("button");
    upBtn.type = "button";
    upBtn.className = "btn-ghost btn-sm";
    upBtn.textContent = "⬆";
    upBtn.title = "Поднять приоритет";
    upBtn.disabled = idx === 0;
    upBtn.addEventListener("click", () => moveLlmProvider(idx, -1));
    tools.appendChild(upBtn);

    const downBtn = document.createElement("button");
    downBtn.type = "button";
    downBtn.className = "btn-ghost btn-sm";
    downBtn.textContent = "⬇";
    downBtn.title = "Опустить приоритет";
    downBtn.disabled = idx === llmProviders.length - 1;
    downBtn.addEventListener("click", () => moveLlmProvider(idx, 1));
    tools.appendChild(downBtn);

    const cloneBtn = document.createElement("button");
    cloneBtn.type = "button";
    cloneBtn.className = "btn-ghost btn-sm";
    cloneBtn.textContent = "📋 Клонировать";
    cloneBtn.title = "Клонировать карточку";
    cloneBtn.addEventListener("click", () => cloneLlmProvider(idx));
    tools.appendChild(cloneBtn);

    const testBtn = document.createElement("button");
    testBtn.type = "button";
    testBtn.className = "btn-secondary btn-sm";
    testBtn.textContent = "🔌 Проверить";
    testBtn.addEventListener("click", () => testLlmProvider(idx));
    tools.appendChild(testBtn);

    if (llmProviders.length > 1) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn-danger-ghost btn-sm";
      delBtn.textContent = "🗑 Удалить";
      delBtn.title = "Удалить из цепочки";
      delBtn.addEventListener("click", () => removeLlmProvider(idx));
      tools.appendChild(delBtn);
    }

    head.appendChild(tools);
    el.appendChild(head);

    const grid = document.createElement("div");
    grid.className = "grid grid-compact";

    // Провайдер
    const provWrap = document.createElement("div");
    const provLbl = document.createElement("label");
    provLbl.textContent = "Провайдер";
    const provSel = document.createElement("select");
    for (const pk of LLM_PROVIDER_ORDER) {
      const pMeta = getProviderMeta(pk);
      const opt = document.createElement("option");
      opt.value = pk;
      opt.textContent = pMeta.label;
      provSel.appendChild(opt);
    }
    provSel.value = card.provider;
    provSel.addEventListener("change", () => {
      const newKind = provSel.value;
      const newMeta = getProviderMeta(newKind);
      card.provider = newKind;
      card.model = newMeta.default_model || "";
      card.base_url = newKind === "gemini" ? "" : (newMeta.default_base_url || "");
      card.api_key_env = "";
      delete llmTestStates[card._uid];
      delete llmLiveModels[card._uid];
      reassignLlmIdsAndEnvs();
      renderLlmProviders();
    });
    provWrap.appendChild(provLbl);
    provWrap.appendChild(provSel);
    grid.appendChild(provWrap);

    // Модель
    const modelWrap = document.createElement("div");
    const modelLblRow = document.createElement("div");
    modelLblRow.className = "llm-label-row";
    const modelLbl = document.createElement("label");
    modelLbl.textContent = liveList ? `Модель (API: ${liveList.length})` : "Модель";
    const refreshModelsBtn = document.createElement("button");
    refreshModelsBtn.type = "button";
    refreshModelsBtn.className = "btn-ghost btn-sm";
    refreshModelsBtn.style.padding = "1px 6px";
    refreshModelsBtn.style.fontSize = "11px";
    refreshModelsBtn.disabled = isLoadingModels;
    refreshModelsBtn.textContent = isLoadingModels ? "⏳ Загрузка..." : "🔄 Список моделей";
    refreshModelsBtn.title = "Загрузить доступные модели с API";
    refreshModelsBtn.addEventListener("click", () => fetchCardLiveModels(idx));
    modelLblRow.appendChild(modelLbl);
    modelLblRow.appendChild(refreshModelsBtn);
    modelWrap.appendChild(modelLblRow);

    const dlId = `dl_${card._uid}`;
    const modelInp = document.createElement("input");
    modelInp.type = "text";
    modelInp.setAttribute("list", dlId);
    modelInp.placeholder = meta.default_model || "Имя модели";
    modelInp.value = card.model || "";
    modelInp.addEventListener("input", () => {
      card.model = modelInp.value.trim();
    });
    const dl = document.createElement("datalist");
    dl.id = dlId;
    for (const m of modelsList) {
      const dopt = document.createElement("option");
      dopt.value = m;
      dl.appendChild(dopt);
    }
    modelWrap.appendChild(modelInp);
    modelWrap.appendChild(dl);
    grid.appendChild(modelWrap);

    // API-ключ
    const keyWrap = document.createElement("div");
    keyWrap.className = "full";
    const keyLblRow = document.createElement("div");
    keyLblRow.className = "llm-label-row";
    const keyLbl = document.createElement("label");
    keyLbl.textContent = `API-ключ (${card.api_key_env})`;
    keyLblRow.appendChild(keyLbl);

    if (meta.key_url) {
      const keyLink = document.createElement("a");
      keyLink.className = "llm-key-link";
      keyLink.href = meta.key_url;
      keyLink.target = "_blank";
      keyLink.rel = "noopener noreferrer";
      keyLink.textContent = meta.key_link_text || meta.key_url;
      keyLblRow.appendChild(keyLink);
    }
    keyWrap.appendChild(keyLblRow);

    const keyRow = document.createElement("div");
    keyRow.className = "row";
    const keyInp = document.createElement("input");
    keyInp.type = isRevealed ? "text" : "password";
    keyInp.placeholder = card.provider === "gemini"
      ? "Один или несколько ключей через запятую..."
      : (meta.requires_key ? "API-ключ..." : "Ключ необязателен");
    keyInp.value = card.api_key || "";
    keyInp.addEventListener("input", () => {
      card.api_key = keyInp.value.trim();
      delete llmTestStates[card._uid];
      delete sessionDeadProviders[card.provider];
      delete sessionDeadProviders[card.id];
    });
    if (focusKeyUid && focusKeyUid === card._uid) focusInput = keyInp;

    const revealBtn = document.createElement("button");
    revealBtn.type = "button";
    revealBtn.className = "btn-ghost btn-sm";
    revealBtn.textContent = isRevealed ? "Скрыть" : "Показать";
    revealBtn.addEventListener("click", () => {
      llmRevealedKeys[card._uid] = !llmRevealedKeys[card._uid];
      keyInp.type = llmRevealedKeys[card._uid] ? "text" : "password";
      revealBtn.textContent = llmRevealedKeys[card._uid] ? "Скрыть" : "Показать";
    });

    keyRow.appendChild(keyInp);
    keyRow.appendChild(revealBtn);
    keyWrap.appendChild(keyRow);
    grid.appendChild(keyWrap);

    if (card.provider !== "gemini") {
      const urlWrap = document.createElement("div");
      urlWrap.className = "full";
      const urlLbl = document.createElement("label");
      urlLbl.textContent = "Base URL (OpenAI-compatible)";
      const urlInp = document.createElement("input");
      urlInp.type = "text";
      urlInp.placeholder = meta.default_base_url || "https://api.example.com/v1";
      urlInp.value = card.base_url || "";
      urlInp.addEventListener("input", () => {
        card.base_url = urlInp.value.trim();
      });
      urlWrap.appendChild(urlLbl);
      urlWrap.appendChild(urlInp);
      grid.appendChild(urlWrap);
    }

    el.appendChild(grid);

    if (testSt) {
      const badge = document.createElement("div");
      badge.className = "llm-test-badge tabular-nums " + (
        testSt.status === "ok"
          ? "llm-test-ok"
          : (testSt.status === "err" ? "llm-test-err" : "llm-test-pending")
      );
      badge.textContent = testSt.text || "";
      if (testSt.title) badge.title = testSt.title;
      el.appendChild(badge);
    }

    container.appendChild(el);
  });

  if (focusInput) focusInput.focus();
}

/* ==========================================================================
   Вкладки 2 и 3: Профили, Паспорт фактов, Источники, AI-настройка
   ========================================================================== */

function renderProfilesSelect(profiles, activeId) {
  if (Array.isArray(profiles)) {
    profilesList = profiles;
    profileNamesMap = {};
    for (const p of profiles) {
      if (p && p.id) profileNamesMap[p.id] = p.name || p.id;
    }
  }
  const sel = $("activeProfileSelect");
  if (sel) {
    sel.textContent = "";
    for (const p of profilesList) {
      const opt = document.createElement("option");
      opt.value = p.id;
      const statusMark = p.enabled === false ? " (выкл.)" : "";
      opt.textContent = `${p.name || p.id}${statusMark}`;
      if (p.id === activeId) opt.selected = true;
      sel.appendChild(opt);
    }
  }
  const vacSel = $("vacProfileFilter");
  if (vacSel) {
    const prev = vacProfileFilterMode || "__current__";
    vacSel.textContent = "";
    const optCur = document.createElement("option");
    optCur.value = "__current__";
    const activeName = profileNamesMap[activeId] || $("profile_name")?.value || "Текущий";
    optCur.textContent = `Профиль: ${activeName}`;
    vacSel.appendChild(optCur);

    const optAll = document.createElement("option");
    optAll.value = "__all__";
    optAll.textContent = "Все профили (общая лента)";
    vacSel.appendChild(optAll);

    for (const p of profilesList) {
      if (p.id === activeId) continue;
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `Профиль: ${p.name || p.id}`;
      vacSel.appendChild(opt);
    }
    const hasOpt = Array.from(vacSel.options).some((o) => o.value === prev);
    vacSel.value = hasOpt ? prev : "__current__";
    vacProfileFilterMode = vacSel.value;
  }
  const delBtn = $("deleteProfileBtn");
  if (delBtn) delBtn.disabled = profilesList.length <= 1;
  syncSimpleProfileSelectOptions();
}

function syncSimpleProfileSelectOptions() {
  const srcSel = $("vacProfileFilter");
  const dstSel = $("simpleVacProfileSelect");
  const grp = $("sfProfileGroup");
  if (!srcSel || !dstSel) return;
  dstSel.textContent = "";
  for (const opt of Array.from(srcSel.options)) {
    const o = document.createElement("option");
    o.value = opt.value;
    o.textContent = opt.textContent;
    dstSel.appendChild(o);
  }
  dstSel.value = srcSel.value;
  if (grp) grp.classList.toggle("hidden", profilesList.length <= 1);
}

async function onSwitchProfileChange() {
  const sel = $("activeProfileSelect");
  if (!sel || !sel.value) return;
  const targetId = sel.value;
  if (targetId === lastSavedProfileId) return;
  await saveSettings(false);
  try {
    const res = await postJson("/api/profiles/switch", { profile_id: targetId });
    if (res && res.state) {
      fillForm(res.state);
      if (Array.isArray(res.learning_rules)) renderLearningRulesList(res.learning_rules);
      else loadLearningRulesForCurrentProfile();
      if (Array.isArray(res.letter_examples)) renderLetterExamplesList(res.letter_examples);
      if (typeof res.unreflected_feedback_count === "number") {
        updateReflectionCounterUI(res.unreflected_feedback_count, res.auto_reflection_threshold);
      }
      renderProfilesSelect(res.profiles || profilesList, res.state.profile_id);
      if (Array.isArray(res.source_health)) renderSourceHealth(res.source_health);
      clearResumeFile();
      hideAiRecommendations();
      toast(`Переключён профиль: «${res.state.profile_name}»`);
      loadVacancies(false);
    }
  } catch (e) {
    toast("Ошибка переключения профиля: " + e.message);
  }
}

async function promptCreateProfile() {
  const name = window.prompt(
    "Введите название нового профиля (например: «AI / LLM» или «Python Backend»):",
    ""
  );
  if (!name || !name.trim()) return;
  await saveSettings(false);
  try {
    const res = await postJson("/api/profiles/create", { name: name.trim() });
    if (res && res.state) {
      fillForm(res.state);
      if (Array.isArray(res.learning_rules)) renderLearningRulesList(res.learning_rules);
      else loadLearningRulesForCurrentProfile();
      if (Array.isArray(res.letter_examples)) renderLetterExamplesList(res.letter_examples);
      if (typeof res.unreflected_feedback_count === "number") {
        updateReflectionCounterUI(res.unreflected_feedback_count, res.auto_reflection_threshold);
      }
      renderProfilesSelect(res.profiles || profilesList, res.state.profile_id);
      clearResumeFile();
      hideAiRecommendations();
      toast(`Создан новый профиль «${res.state.profile_name}».`);
      loadVacancies(false);
    }
  } catch (e) {
    toast("Ошибка создания профиля: " + e.message);
  }
}

async function onToggleCurrentProfileEnabled() {
  const chk = $("profile_enabled");
  if (!chk) return;
  try {
    const res = await postJson("/api/profiles/toggle", {
      profile_id: $("profile_id").value || lastSavedProfileId,
      enabled: Boolean(chk.checked),
    });
    if (res && Array.isArray(res.profiles)) {
      renderProfilesSelect(res.profiles, $("profile_id").value || lastSavedProfileId);
    }
    toast(chk.checked ? "Профиль включён для автопоиска." : "Профиль отключён от автопоиска.");
  } catch (e) {
    toast("Ошибка изменения активности: " + e.message);
  }
}

async function deleteCurrentProfile() {
  if (profilesList.length <= 1) {
    toast("Нельзя удалить единственный профиль.");
    return;
  }
  const curName = $("profile_name").value || $("profile_id").value;
  if (!window.confirm(`Удалить профиль «${curName}» из конфигурации? (Вакансии в БД сохранятся)`)) {
    return;
  }
  try {
    const res = await postJson("/api/profiles/delete", {
      profile_id: $("profile_id").value || lastSavedProfileId,
    });
    if (res && res.state) {
      fillForm(res.state);
      renderProfilesSelect(res.profiles || [], res.state.profile_id);
      toast(`Профиль удалён. Активен: «${res.state.profile_name}».`);
      loadVacancies(false);
    }
  } catch (e) {
    toast("Ошибка удаления профиля: " + e.message);
  }
}

function renderSourceHealth(items) {
  const box = $("sourceHealthBox");
  if (!box) return;
  box.textContent = "";
  if (!Array.isArray(items) || !items.length) return;
  for (const it of items) {
    const card = document.createElement("div");
    const hasWarn = Boolean(it.last_error) || (it.enabled && it.runs > 0 && Number(it.last_fetched || 0) === 0);
    card.className = "source-health-item" + (hasWarn ? " is-warn" : "");
    const head = document.createElement("div");
    head.className = "source-health-head";
    const nameEl = document.createElement("span");
    nameEl.textContent = it.label || it.source;
    const badgeEl = document.createElement("span");
    if (!it.enabled) {
      badgeEl.textContent = "выкл.";
      badgeEl.style.color = "var(--muted)";
    } else if (it.last_error) {
      badgeEl.textContent = "⚠️ сбой";
      badgeEl.style.color = "#fcd34d";
    } else if (it.runs > 0) {
      badgeEl.textContent = `✓ ${it.last_fetched ?? 0} вак.`;
      badgeEl.style.color = "var(--success-text)";
    } else {
      badgeEl.textContent = "ожидает";
      badgeEl.style.color = "var(--muted)";
    }
    head.appendChild(nameEl);
    head.appendChild(badgeEl);
    card.appendChild(head);

    const sub = document.createElement("div");
    sub.className = "source-health-sub";
    if (it.last_error) {
      sub.textContent = it.last_error;
    } else if (it.runs > 0) {
      sub.textContent = `Всего: ${it.total_fetched || 0} (запусков: ${it.runs})`;
    } else {
      sub.textContent = "Запусков ещё не было";
    }
    card.appendChild(sub);
    box.appendChild(card);
  }
}

async function refreshSourceHealth() {
  try {
    const pid = encodeURIComponent($("profile_id").value || "");
    const r = await fetch(`/api/state?profile_id=${pid}`);
    if (!r.ok) return;
    const d = await r.json();
    if (d.source_health) renderSourceHealth(d.source_health);
    if (d.dead_providers) applyDeadProviderStatuses(d.dead_providers);
  } catch (_) {}
}

function normalizeFacts(raw) {
  const src = (raw && typeof raw === "object") ? raw : {};
  const toArr = (v) => Array.isArray(v) ? v.map((x) => String(x || "").trim()).filter(Boolean) : [];
  return {
    confirmed_skills: toArr(src.confirmed_skills),
    confirmed_domains: toArr(src.confirmed_domains),
    experience_breakdown: toArr(src.experience_breakdown),
    not_claimed_domains: toArr(src.not_claimed_domains),
    projects_brief: toArr(src.projects_brief),
  };
}

function renderFactsPreview(facts) {
  const f = normalizeFacts(facts);
  const cntEl = $("factsSummaryCount");
  const bodyEl = $("factsPreviewBody");
  if (!bodyEl) return;
  bodyEl.textContent = "";

  const skillsCnt = f.confirmed_skills.length;
  const expCnt = f.experience_breakdown.length;
  const notCnt = f.not_claimed_domains.length;
  const hasAny = Boolean(skillsCnt || expCnt || notCnt || f.confirmed_domains.length || f.projects_brief.length);

  if (cntEl) {
    cntEl.textContent = hasAny ? `навыков: ${skillsCnt} · границ: ${notCnt}` : "пусто";
  }
  if (!hasAny) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "Паспорт фактов заполнится автоматически после разбора резюме через AI.";
    bodyEl.appendChild(empty);
    return;
  }

  if (skillsCnt) {
    const sec = document.createElement("div");
    const ttl = document.createElement("div");
    ttl.className = "facts-sec-title";
    ttl.textContent = "Подтверждённые навыки";
    const chips = document.createElement("div");
    chips.className = "facts-chips";
    for (const sk of f.confirmed_skills) {
      const sp = document.createElement("span");
      sp.className = "fact-chip";
      sp.textContent = sk;
      chips.appendChild(sp);
    }
    sec.appendChild(ttl);
    sec.appendChild(chips);
    bodyEl.appendChild(sec);
  }

  if (notCnt) {
    const sec = document.createElement("div");
    const ttl = document.createElement("div");
    ttl.className = "facts-sec-title";
    ttl.textContent = "Границы опыта (не приписывать)";
    const chips = document.createElement("div");
    chips.className = "facts-chips";
    for (const nc of f.not_claimed_domains) {
      const sp = document.createElement("span");
      sp.className = "fact-chip fact-chip-warn";
      sp.textContent = nc;
      chips.appendChild(sp);
    }
    sec.appendChild(ttl);
    sec.appendChild(chips);
    bodyEl.appendChild(sec);
  }
}

function linesToList(val) {
  return String(val || "")
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean);
}

function formatLanguagesToTextarea(langsObj) {
  if (!langsObj || typeof langsObj !== "object") return "";
  return Object.entries(langsObj)
    .filter(([k, v]) => String(k || "").trim() && String(v || "").trim())
    .map(([k, v]) => `${String(k).trim()}: ${String(v).trim()}`)
    .join("\n");
}

function parseLanguagesFromTextarea(rawText) {
  const out = {};
  for (const rawLine of String(rawText || "").split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    let sepIdx = line.indexOf(":");
    let sepLen = 1;
    if (sepIdx < 0) {
      sepIdx = line.indexOf("—");
      sepLen = 1;
    }
    if (sepIdx < 0) {
      sepIdx = line.indexOf(" - ");
      sepLen = 3;
    }
    if (sepIdx <= 0) continue;
    const key = line.slice(0, sepIdx).trim().toLowerCase();
    const val = line.slice(sepIdx + sepLen).trim();
    if (key && val) out[key] = val;
  }
  return out;
}

function parseCommaList(val) {
  return String(val || "")
    .replace(/\r?\n/g, ",")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
}

function setProfileLearnMode(mode) {
  const isCritique = mode === "critique";
  $("profModeCritiqueBtn")?.classList.toggle("active", isCritique);
  $("profModeQuickBtn")?.classList.toggle("active", !isCritique);
  $("profLearnCritiqueBox")?.classList.toggle("hidden", !isCritique);
  $("profLearnQuickBox")?.classList.toggle("hidden", isCritique);
}

function updateReflectionCounterUI(count, threshold) {
  if (typeof count === "number" && !Number.isNaN(count)) {
    unreflectedFeedbackCount = Math.max(0, Math.round(count));
  }
  if (typeof threshold === "number" && threshold > 0) {
    autoReflectionThreshold = Math.round(threshold);
  }
  const hintEl = $("reflectPendingHint");
  if (hintEl) {
    hintEl.textContent = `(${unreflectedFeedbackCount}/${autoReflectionThreshold})`;
  }
  const badgeEl = $("unreflectedBadge");
  if (badgeEl) {
    if (unreflectedFeedbackCount > 0) {
      badgeEl.textContent = `новых решений: ${unreflectedFeedbackCount}/${autoReflectionThreshold}`;
      badgeEl.classList.remove("hidden");
    } else {
      badgeEl.classList.add("hidden");
    }
  }
}

function renderLearningRulesList(rules) {
  if (Array.isArray(rules)) learningRulesCache = rules;
  const listEl = $("learningRulesList");
  const cntEl = $("learningRulesCount");
  const activeCount = learningRulesCache.filter((r) => r && r.enabled !== false).length;
  if (cntEl) {
    cntEl.textContent = learningRulesCache.length
      ? `активно: ${activeCount} / ${learningRulesCache.length}`
      : "0 правил";
  }
  if (!listEl) return;
  listEl.textContent = "";

  if (!learningRulesCache.length) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "Пока нет выученных правил. Вставь разбор ошибок выше, обучи бота на письме или добавь правило из карточки вакансии.";
    listEl.appendChild(empty);
    return;
  }

  for (const rule of learningRulesCache) {
    const row = document.createElement("div");
    row.className = "learning-rule-item" + (rule.enabled === false ? " is-disabled" : "");
    row.dataset.ruleId = String(rule.id);

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.checked = rule.enabled !== false;
    chk.title = "Включить / выключить правило";
    chk.addEventListener("change", () => toggleLearningRule(rule.id, chk.checked));
    row.appendChild(chk);

    const scopeSel = document.createElement("select");
    scopeSel.className = "learning-rule-scope-sel";
    for (const [k, lbl] of Object.entries(LEARNING_SCOPE_LABELS)) {
      const opt = document.createElement("option");
      opt.value = k;
      opt.textContent = lbl;
      if ((rule.scope || "all") === k) opt.selected = true;
      scopeSel.appendChild(opt);
    }
    scopeSel.addEventListener("change", () => updateLearningRuleFields(rule.id, { scope: scopeSel.value }));
    row.appendChild(scopeSel);

    const originKey = String(rule.origin || "manual").toLowerCase();
    const originMeta = LEARNING_ORIGIN_META[originKey] || LEARNING_ORIGIN_META.manual;
    const originTag = document.createElement("span");
    originTag.className = `rule-origin-badge ${originMeta.cls}`;
    originTag.textContent = originMeta.label;
    originTag.title = originMeta.title;
    row.appendChild(originTag);

    const textWrap = document.createElement("div");
    textWrap.className = "learning-rule-text-wrap";
    const textEl = document.createElement("div");
    textEl.className = "learning-rule-text";
    textEl.textContent = String(rule.rule_text || "");
    textWrap.appendChild(textEl);
    row.appendChild(textWrap);

    const actions = document.createElement("div");
    actions.className = "learning-rule-actions";

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn-ghost btn-sm";
    editBtn.textContent = "✏️";
    editBtn.title = "Редактировать текст правила";
    editBtn.addEventListener("click", () => {
      const edited = window.prompt("Изменить правило обучения для AI:", String(rule.rule_text || ""));
      if (edited === null || !edited.trim()) return;
      updateLearningRuleFields(rule.id, { rule_text: edited.trim() });
    });
    actions.appendChild(editBtn);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn-danger-ghost btn-sm";
    delBtn.textContent = "🗑";
    delBtn.title = "Удалить правило";
    delBtn.addEventListener("click", () => deleteLearningRuleById(rule.id));
    actions.appendChild(delBtn);

    row.appendChild(actions);
    listEl.appendChild(row);
  }
}

function renderLetterExamplesList(examples) {
  if (Array.isArray(examples)) letterExamplesCache = examples;
  const listEl = $("letterExamplesList");
  const cntEl = $("letterExamplesCount");
  if (cntEl) {
    cntEl.textContent = letterExamplesCache.length ? `${letterExamplesCache.length} шт.` : "0 эталонов";
  }
  if (!listEl) return;
  listEl.textContent = "";

  if (!letterExamplesCache.length) {
    const empty = document.createElement("div");
    empty.className = "hint";
    empty.textContent = "Эталонных писем пока нет. Отредактируй или вставь удачное письмо на карточке вакансии и нажми «🎓 Обучить на этом письме».";
    listEl.appendChild(empty);
    return;
  }

  for (const ex of letterExamplesCache) {
    const card = document.createElement("div");
    card.className = "letter-example-card";

    const head = document.createElement("div");
    head.className = "letter-example-head";

    const titleEl = document.createElement("div");
    titleEl.className = "letter-example-title";
    const vTitle = String(ex.vacancy_title || "Вакансия").trim();
    const vComp = String(ex.company || "").trim();
    titleEl.textContent = vComp ? `${vTitle} · ${vComp}` : vTitle;
    head.appendChild(titleEl);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn-danger-ghost btn-sm";
    delBtn.textContent = "🗑";
    delBtn.title = "Удалить эталонное письмо из памяти";
    delBtn.addEventListener("click", () => deleteLetterExampleById(ex.id));
    head.appendChild(delBtn);
    card.appendChild(head);

    if (ex.learned_summary) {
      const lessonEl = document.createElement("div");
      lessonEl.className = "letter-example-lesson";
      lessonEl.textContent = `Урок: ${ex.learned_summary}`;
      card.appendChild(lessonEl);
    }

    const previewDet = document.createElement("details");
    previewDet.className = "letter-example-preview";
    const pSum = document.createElement("summary");
    pSum.textContent = "Показать текст эталона ▾";
    const pBody = document.createElement("div");
    pBody.className = "letter-example-body";
    pBody.textContent = String(ex.golden_letter || "");
    previewDet.appendChild(pSum);
    previewDet.appendChild(pBody);
    card.appendChild(previewDet);

    listEl.appendChild(card);
  }
}

async function deleteLetterExampleById(exampleId) {
  try {
    const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
    const res = await postJson("/api/letter-examples/delete", { id: exampleId, profile_id: pid });
    if (res && Array.isArray(res.letter_examples)) renderLetterExamplesList(res.letter_examples);
    toast("Эталонное письмо удалено.");
    await pollLogs();
  } catch (e) {
    toast("Ошибка удаления эталона: " + e.message);
  }
}

async function runHistoryReflectionFromUi() {
  const btn = $("reflectHistoryBtn");
  if (btn && btn.disabled) return;
  const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
  if (btn) btn.disabled = true;
  toast("🔄 AI анализирует историю ваших решений и обновляет правила...");
  try {
    const res = await postJson("/api/learning-rules/reflect", { profile_id: pid });
    if (Array.isArray(res.rules)) renderLearningRulesList(res.rules);
    updateReflectionCounterUI(res.unreflected_feedback_count ?? 0, res.auto_reflection_threshold);
    const addedCnt = Array.isArray(res.rules_added) ? res.rules_added.length : 0;
    const updCnt = Array.isArray(res.rules_updated) ? res.rules_updated.length : 0;
    toast(`🧠 ${res.summary || "История осмыслена"} (+${addedCnt} / ~${updCnt})`);
    await pollLogs();
  } catch (e) {
    toast("Ошибка осмысления истории: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runRescoreBorderlineFromUi() {
  const btn = $("rescoreBorderlineBtn");
  const box = $("rescoreProgressBox");
  const stageEl = $("rescoreProgressStage");
  const pctEl = $("rescoreProgressPct");
  const fillEl = $("rescoreProgressFill");
  const sumEl = $("rescoreSummaryText");
  if (btn && btn.disabled) return;
  if (rescorePollTimer) {
    clearTimeout(rescorePollTimer);
    rescorePollTimer = null;
  }

  const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
  const minScoreVal = Math.max(36, Math.min(100, Number($("min_score")?.value || profileMinScore || 65)));

  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Переоценка...";
  }
  if (box) box.classList.remove("hidden");
  if (sumEl) {
    sumEl.classList.add("hidden");
    sumEl.textContent = "";
  }
  if (stageEl) stageEl.textContent = `Запускаю переоценку пограничных (35–${minScoreVal - 1})...`;
  if (pctEl) pctEl.textContent = "5%";
  if (fillEl) fillEl.style.width = "5%";

  const resetBtn = () => {
    if (btn) {
      btn.disabled = false;
      btn.textContent = `♻️ Переоценить пограничные (35–${minScoreVal - 1})`;
    }
  };

  try {
    const startRes = await postJson("/api/vacancies/rescore-borderline", {
      profile_id: pid,
      min_border: 35,
      max_border: minScoreVal,
      async: true,
    });
    const taskId = startRes.task_id;
    if (!taskId) throw new Error("Сервер не вернул task_id.");

    const pollStep = async () => {
      try {
        const r = await fetch(`/api/rescore-borderline/status?task_id=${encodeURIComponent(taskId)}`);
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);

        const pct = Math.max(0, Math.min(100, Number(d.percent || 0)));
        if (stageEl) stageEl.textContent = d.stage || "Переоценка...";
        if (pctEl) pctEl.textContent = `${pct}%`;
        if (fillEl) fillEl.style.width = `${pct}%`;

        if (d.status === "running") {
          rescorePollTimer = setTimeout(pollStep, 600);
          return;
        }
        rescorePollTimer = null;
        resetBtn();

        if (d.status === "error") {
          if (sumEl) {
            sumEl.textContent = `⚠️ Ошибка: ${d.error || "сбой переоценки"}`;
            sumEl.classList.remove("hidden");
          }
          toast("Ошибка переоценки: " + (d.error || "сбой"));
          await pollLogs();
          return;
        }

        const res = d.result || {};
        const rescored = Number(res.rescored_count || 0);
        const promotedCnt = Number(res.promoted_count || 0);
        const thr = Number(res.max_border || minScoreVal);
        const summaryLine = `✅ Переоценено ${rescored}, поднялись в >=${thr}: ${promotedCnt}`;
        if (sumEl) {
          sumEl.textContent = summaryLine;
          sumEl.classList.remove("hidden");
        }
        toast(summaryLine);
        await loadVacancies(false);
        await pollLogs();
      } catch (err) {
        rescorePollTimer = null;
        resetBtn();
        toast("Ошибка опроса переоценки: " + err.message);
      }
    };
    rescorePollTimer = setTimeout(pollStep, 400);
  } catch (e) {
    resetBtn();
    toast("Ошибка переоценки: " + e.message);
  }
}

async function blacklistVacancyCompany(vac, btnEl = null) {
  let companyName = String((vac && vac.company) || "").trim();
  const isPlaceholder = !companyName
    || companyName.toLowerCase().startsWith("telegram @")
    || ["не указана", "не указано", "см. описание", "unknown"].includes(companyName.toLowerCase());
  if (isPlaceholder) {
    const manual = window.prompt("Укажи название компании (или подстроку) для добавления в чёрный список:", "");
    if (!manual || !manual.trim()) return;
    companyName = manual.trim();
  } else {
    const ok = window.confirm(
      `Добавить компанию «${companyName}» в чёрный список профиля и скрыть все её новые вакансии?`
    );
    if (!ok) return;
  }

  const prevLabel = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "⏳ В ЧС...";
  }
  try {
    const pid = String((vac && vac.profile_id) || $("profile_id")?.value || lastSavedProfileId || "").trim();
    const res = await postJson("/api/companies/blacklist", {
      company: companyName,
      profile_id: pid,
      vacancy_id: vac ? (vac.id ?? null) : null,
      url: vac ? (vac.url || "") : "",
      mode: vacMode || "",
    });
    if (Array.isArray(res.company_blacklist)) {
      currentCompanyBlacklist = res.company_blacklist.slice();
    }
    const skippedCnt = Number(res.skipped_count || 0);
    toast(`⛔ Компания «${res.company || companyName}» добавлена в ЧС (скрыто новых вакансий: ${skippedCnt}).`);
    await loadVacancies(false);
    await pollLogs();
  } catch (e) {
    toast("Ошибка добавления в ЧС: " + e.message);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = prevLabel || "⛔ Компанию в ЧС";
    }
  }
}

async function ingestCritiqueRequest(critiqueText, vacancy = null, btnEl = null, resultEl = null) {
  const clean = String(critiqueText || "").trim();
  if (clean.length < 10) {
    toast("Вставь текст разбора ошибок (минимум 10 символов).");
    return null;
  }
  const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
  const prevLabel = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "⏳ Усваиваю разбор...";
  }
  try {
    const payload = {
      profile_id: pid,
      critique_text: clean,
    };
    if (vacancy) {
      if (vacancy.id !== undefined && vacancy.id !== null) payload.vacancy_id = vacancy.id;
      if (vacancy.url) payload.url = vacancy.url;
    }
    const res = await postJson("/api/learning-rules/ingest-critique", payload);
    if (Array.isArray(res.rules)) renderLearningRulesList(res.rules);
    const addedCnt = Array.isArray(res.rules_added) ? res.rules_added.length : 0;
    const updCnt = Array.isArray(res.rules_updated) ? res.rules_updated.length : 0;
    const msg = `${res.summary || "Разбор усвоен"} (добавлено: ${addedCnt}, обновлено: ${updCnt})`;
    if (resultEl) {
      resultEl.textContent = `✓ ${msg}`;
      resultEl.classList.remove("hidden");
    }
    toast(`🎓 ${msg}`);
    await pollLogs();
    return res;
  } catch (e) {
    toast("Ошибка разбора критики: " + e.message);
    return null;
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = prevLabel || "🧠 Разобрать и усвоить";
    }
  }
}

async function ingestCritiqueFromProfile() {
  const ta = $("profCritiqueTextarea");
  const btn = $("ingestCritiqueProfileBtn");
  const resEl = $("profCritiqueResult");
  if (!ta) return;
  const ok = await ingestCritiqueRequest(ta.value, null, btn, resEl);
  if (ok) ta.value = "";
}

async function loadLearningRulesForCurrentProfile() {
  try {
    const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
    const r = await fetch(`/api/learning-rules?profile_id=${encodeURIComponent(pid)}`);
    if (!r.ok) return;
    const d = await r.json();
    if (d && Array.isArray(d.rules)) renderLearningRulesList(d.rules);
    if (d && Array.isArray(d.letter_examples)) renderLetterExamplesList(d.letter_examples);
    if (d && typeof d.unreflected_feedback_count === "number") {
      updateReflectionCounterUI(d.unreflected_feedback_count, d.auto_reflection_threshold);
    }
  } catch (_) {}
}

async function addLearningRule(ruleText, scope = "all", sourceVacancyId = null) {
  const clean = String(ruleText || "").trim();
  if (!clean) {
    toast("Введи текст правила обучения.");
    return null;
  }
  const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
  try {
    const res = await postJson("/api/learning-rules", {
      profile_id: pid,
      scope: scope || "all",
      rule_text: clean,
      source_vacancy_id: sourceVacancyId,
      enabled: true,
    });
    if (res && Array.isArray(res.rules)) renderLearningRulesList(res.rules);
    toast("🧠 Правило сохранено — AI будет учитывать его при оценке и генерации писем!");
    await pollLogs();
    return res.rule || null;
  } catch (e) {
    toast("Ошибка сохранения правила: " + e.message);
    return null;
  }
}

async function addLearningRuleFromProfile() {
  const inp = $("newLearningRuleText");
  const sc = $("newLearningRuleScope");
  if (!inp) return;
  const created = await addLearningRule(inp.value, sc ? sc.value : "all", null);
  if (created) inp.value = "";
}

async function toggleLearningRule(ruleId, enabled) {
  await updateLearningRuleFields(ruleId, { enabled: Boolean(enabled) });
}

async function updateLearningRuleFields(ruleId, patch) {
  try {
    const res = await postJson("/api/learning-rules/update", { id: ruleId, ...patch });
    if (res && Array.isArray(res.rules)) renderLearningRulesList(res.rules);
    toast("Правило обновлено.");
  } catch (e) {
    toast("Ошибка обновления правила: " + e.message);
    await loadLearningRulesForCurrentProfile();
  }
}

async function deleteLearningRuleById(ruleId) {
  try {
    const pid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId || "";
    const res = await postJson("/api/learning-rules/delete", { id: ruleId, profile_id: pid });
    if (res && Array.isArray(res.rules)) renderLearningRulesList(res.rules);
    toast("Правило удалено.");
    await pollLogs();
  } catch (e) {
    toast("Ошибка удаления правила: " + e.message);
  }
}

function updateHonestyMapBadge() {
  const badge = $("honestyMapSummary");
  if (!badge) return;
  const h = linesToList($("tier_hands_on")?.value).length;
  const a = linesToList($("tier_ai_assisted")?.value).length;
  const n = linesToList($("tier_hard_no")?.value).length;
  const rc = linesToList($("real_cases")?.value).length;
  const ex = parseCommaList($("excluded_projects_for_letters")?.value).length;
  const nr = linesToList($("non_target_roles")?.value).length;
  badge.textContent = (h || a || n || rc || ex || nr)
    ? `уровней: ${h + a + n} · бан-лист: ${ex} · ролей: ${nr}`
    : "пусто";
}

function formatCoverLetterModelBadge(rawModel) {
  const s = String(rawModel || "").trim();
  if (!s) return "";
  const low = s.toLowerCase();
  if (low.includes("gemini-3.5-flash-lite")) return "flash-lite (резерв)";
  if (low.includes("gemini-3.5-flash")) return "gemini-3.5-flash";
  if (low.includes("gpt-oss-120b")) return "groq · gpt-oss-120b";
  if (low.includes("llama-3.3-70b")) return "groq · llama-3.3-70b";
  if (low.includes("qwen")) return `groq · ${s.split(":").pop()}`;
  const parts = s.split(":");
  return parts.length === 2 ? `${parts[0]} · ${parts[1]}` : s;
}

function fillForm(s) {
  const rawCards = Array.isArray(s.llm_providers) && s.llm_providers.length
    ? s.llm_providers
    : [{
      id: "primary",
      provider: inferProviderKindJs(s.provider_label || "gemini", s.base_url || ""),
      model: s.model || "",
      api_key: s.api_key || "",
      base_url: s.base_url || "",
      enabled: true,
    }];
  llmProviders = rawCards.map((item, idx) => makeLlmCardObj(item, idx));
  reassignLlmIdsAndEnvs();
  renderLlmProviders();

  $("telegram_bot_token").value = s.telegram_bot_token || "";
  $("telegram_chat_id").value = s.telegram_chat_id || "";
  const tzVal = (s.tz_offset_hours !== null && s.tz_offset_hours !== undefined && s.tz_offset_hours !== "")
    ? s.tz_offset_hours
    : DEFAULT_TZ;
  $("tz_offset_hours").value = tzVal;
  $("profile_id").value = s.profile_id || "my_track";
  lastSavedProfileId = $("profile_id").value;
  $("profile_name").value = s.profile_name || "";
  if ($("profile_enabled")) $("profile_enabled").checked = s.profile_enabled !== undefined ? Boolean(s.profile_enabled) : true;
  $("language").value = s.language || "ru";
  $("bio").value = s.bio || "";
  if ($("email")) $("email").value = s.email || "";
  if ($("portfolio_url")) $("portfolio_url").value = s.portfolio_url || "";
  if ($("telegram_contact")) $("telegram_contact").value = s.telegram_contact || "";
  if ($("whatsapp_contact")) $("whatsapp_contact").value = s.whatsapp_contact || "";
  if ($("salary_expectation")) $("salary_expectation").value = s.salary_expectation || "";
  if ($("languages_input")) $("languages_input").value = formatLanguagesToTextarea(s.languages);
  currentExcludedProjects = Array.isArray(s.excluded_projects_for_letters) ? s.excluded_projects_for_letters.slice() : [];
  currentCompanyBlacklist = Array.isArray(s.company_blacklist) ? s.company_blacklist.slice() : [];
  if ($("excluded_projects_for_letters")) $("excluded_projects_for_letters").value = currentExcludedProjects.join(", ");
  if ($("non_target_roles")) $("non_target_roles").value = Array.isArray(s.non_target_roles) ? s.non_target_roles.join("\n") : "";
  if ($("honesty_rules")) $("honesty_rules").value = s.honesty_rules || "";
  if ($("projects_bank")) $("projects_bank").value = s.projects_bank || "";
  const stObj = (s.skill_tiers && typeof s.skill_tiers === "object") ? s.skill_tiers : {};
  if ($("tier_hands_on")) $("tier_hands_on").value = Array.isArray(stObj.hands_on_experience) ? stObj.hands_on_experience.join("\n") : "";
  if ($("tier_ai_assisted")) $("tier_ai_assisted").value = Array.isArray(stObj.ai_assisted_stack) ? stObj.ai_assisted_stack.join("\n") : "";
  if ($("tier_hard_no")) $("tier_hard_no").value = Array.isArray(stObj.hard_no_claims) ? stObj.hard_no_claims.join("\n") : "";
  if ($("real_cases")) $("real_cases").value = s.real_cases || "";
  updateHonestyMapBadge();
  $("custom_instructions").value = s.custom_instructions || "";
  $("queries").value = (s.queries || []).join(", ");
  $("fulltext_queries").value = (s.fulltext_queries || []).join(", ");
  $("stop_words_title").value = (s.stop_words_title || []).join(", ");
  $("remote_only").checked = Boolean(s.remote_only);
  $("allowed_office_cities").value = (s.allowed_office_cities || []).join(", ");
  $("min_salary").value = s.min_salary ?? "";
  $("salary_currency").value = s.salary_currency || "RUB";
  $("min_score").value = s.min_score ?? 65;
  updateMatchingScoreOption(s.min_score ?? 65);
  $("max_ai_per_run").value = s.max_ai_per_run ?? 36;
  profileStrictPrecheck = s.strict_precheck !== undefined ? Boolean(s.strict_precheck) : false;
  if ($("strict_precheck")) $("strict_precheck").checked = profileStrictPrecheck;
  $("telegram_channels").value = (s.telegram_channels || []).join(", ");
  extraLists = {
    must_have: s.must_have || [],
    nice_to_have: s.nice_to_have || [],
    deal_breakers: s.deal_breakers || [],
    tg_keywords: s.tg_keywords || [],
  };
  currentFacts = normalizeFacts(s.facts);
  renderFactsPreview(currentFacts);
  for (const [key] of SOURCES) {
    const cb = $(`src_${key}`);
    if (cb) cb.checked = Boolean((s.enabled_sources || {})[key]);
  }
  syncSimpleInputsFromAdvanced();
  applyDeadProviderStatuses(sessionDeadProviders);
  refreshOnboardingVisualState();
}

function readForm() {
  if (uiMode === "simple") {
    syncAdvancedFromSimpleInputs();
  }
  reassignLlmIdsAndEnvs();
  const cleanLlm = llmProviders.map((c) => ({
    id: c.id,
    provider: c.provider,
    model: String(c.model || "").trim(),
    api_key_env: c.api_key_env,
    api_key: String(c.api_key || "").trim(),
    base_url: c.provider === "gemini" ? "" : String(c.base_url || "").trim(),
    enabled: Boolean(c.enabled),
  }));
  const first = cleanLlm[0] || { provider: "gemini", model: "gemini-3.5-flash-lite", api_key: "", base_url: "" };
  const firstMeta = getProviderMeta(first.provider);

  const enabled_sources = {};
  for (const [key] of SOURCES) enabled_sources[key] = Boolean($(`src_${key}`)?.checked);
  return {
    provider_label: firstMeta.label,
    api_key: first.api_key,
    model: first.model,
    base_url: first.base_url,
    llm_providers: cleanLlm,
    telegram_bot_token: $("telegram_bot_token").value,
    telegram_chat_id: $("telegram_chat_id").value,
    tz_offset_hours: $("tz_offset_hours").value,
    profile_id: $("profile_id").value,
    previous_profile_id: lastSavedProfileId || "",
    profile_name: $("profile_name").value,
    profile_enabled: $("profile_enabled") ? Boolean($("profile_enabled").checked) : true,
    language: $("language").value,
    bio: $("bio").value,
    email: $("email") ? $("email").value : "",
    portfolio_url: $("portfolio_url") ? $("portfolio_url").value : "",
    telegram_contact: $("telegram_contact") ? $("telegram_contact").value : "",
    whatsapp_contact: $("whatsapp_contact") ? $("whatsapp_contact").value : "",
    salary_expectation: $("salary_expectation") ? $("salary_expectation").value : "",
    languages: $("languages_input") ? parseLanguagesFromTextarea($("languages_input").value) : {},
    excluded_projects_for_letters: $("excluded_projects_for_letters")
      ? parseCommaList($("excluded_projects_for_letters").value)
      : [],
    non_target_roles: $("non_target_roles") ? linesToList($("non_target_roles").value) : [],
    honesty_rules: $("honesty_rules") ? $("honesty_rules").value : "",
    projects_bank: $("projects_bank") ? $("projects_bank").value : "",
    skill_tiers: {
      hands_on_experience: linesToList($("tier_hands_on") ? $("tier_hands_on").value : ""),
      ai_assisted_stack: linesToList($("tier_ai_assisted") ? $("tier_ai_assisted").value : ""),
      hard_no_claims: linesToList($("tier_hard_no") ? $("tier_hard_no").value : ""),
    },
    real_cases: $("real_cases") ? $("real_cases").value : "",
    custom_instructions: $("custom_instructions").value,
    queries: $("queries").value,
    fulltext_queries: $("fulltext_queries").value,
    stop_words_title: $("stop_words_title").value,
    company_blacklist: currentCompanyBlacklist.slice(),
    remote_only: $("remote_only").checked,
    allowed_office_cities: $("allowed_office_cities").value,
    min_salary: $("min_salary").value,
    salary_currency: $("salary_currency").value,
    min_score: $("min_score").value,
    max_ai_per_run: $("max_ai_per_run").value,
    strict_precheck: $("strict_precheck") ? Boolean($("strict_precheck").checked) : false,
    telegram_channels: $("telegram_channels").value,
    enabled_sources,
    facts: currentFacts,
    ...extraLists,
  };
}

async function saveSettings(notify = true) {
  try {
    const res = await postJson("/api/save", readForm());
    if (!res || !res.ok) throw new Error((res && res.error) || "Не удалось сохранить настройки.");
    if (res.profile_id) {
      $("profile_id").value = res.profile_id;
      lastSavedProfileId = res.profile_id;
    } else {
      lastSavedProfileId = ($("profile_id").value || "").trim();
    }
    if (Array.isArray(res.profiles)) {
      renderProfilesSelect(res.profiles, lastSavedProfileId);
    }
    syncSimpleInputsFromAdvanced();
    if (Array.isArray(res.llm_providers) && res.llm_providers.length === llmProviders.length) {
      res.llm_providers.forEach((srvCard, i) => {
        llmProviders[i].id = srvCard.id || llmProviders[i].id;
        llmProviders[i].api_key_env = srvCard.api_key_env || llmProviders[i].api_key_env;
      });
      renderLlmProviders();
    }
    updateMatchingScoreOption($("min_score").value);
    if ($("excluded_projects_for_letters")) {
      currentExcludedProjects = parseCommaList($("excluded_projects_for_letters").value);
    }
    if ($("strict_precheck")) profileStrictPrecheck = Boolean($("strict_precheck").checked);
    if (notify) toast("Настройки сохранены (.env + config.yaml + профиль).");
    await pollLogs();
    return res;
  } catch (e) {
    toast("Ошибка сохранения: " + e.message);
    await pollLogs();
    return null;
  }
}

async function detectChatId() {
  const simpleTokEl = $("simple_tg_token");
  if (uiMode === "simple" && simpleTokEl && simpleTokEl.value.trim()) {
    $("telegram_bot_token").value = simpleTokEl.value.trim();
  }
  const token = $("telegram_bot_token").value.trim();
  if (!token) {
    toast("Сначала вставь Bot Token от @BotFather");
    return;
  }
  $("detectBtn").disabled = true;
  if ($("simpleDetectBtn")) $("simpleDetectBtn").disabled = true;
  try {
    const res = await postJson("/api/detect-chat", { token });
    if (res.chat_id) {
      $("telegram_chat_id").value = res.chat_id;
      if ($("simple_tg_chat_id")) $("simple_tg_chat_id").value = res.chat_id;
      setSimpleStatusPill("statusSimpleTelegram", "ok", "🟢 Подключён");
      toast(res.message || `Chat ID найден: ${res.chat_id}`);
    } else {
      toast(res.message || "Нажми /start в своём боте и повтори.");
      if (res.bot_url) window.open(res.bot_url, "_blank");
    }
    await pollLogs();
  } catch (e) {
    toast("Ошибка: " + e.message);
    await pollLogs();
  } finally {
    $("detectBtn").disabled = false;
    if ($("simpleDetectBtn")) $("simpleDetectBtn").disabled = false;
  }
}

/* AI-разбор резюме и подбор Telegram-каналов */
function mergeUniqueCommaList(currentVal, appendVal) {
  const toItems = (txt) => String(txt || "")
    .replace(/\n/g, ",")
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);
  const items = toItems(currentVal);
  const seen = new Set(items.map((x) => x.toLowerCase()));
  for (const item of toItems(appendVal)) {
    const low = item.toLowerCase();
    if (!seen.has(low)) {
      seen.add(low);
      items.push(item);
    }
  }
  return items.join(", ");
}

function flashField(el) {
  if (!el) return;
  el.classList.remove("field-updated");
  void el.offsetWidth;
  el.classList.add("field-updated");
  setTimeout(() => el.classList.remove("field-updated"), 1600);
}

function hideAiRecommendations() {
  $("aiRecommendationsPanel")?.classList.add("hidden");
}

function renderAiProgress(data) {
  const box = $("aiProgressBox");
  if (!box) return;
  box.classList.remove("hidden");
  const pct = Math.max(0, Math.min(100, Number(data.percent || 0)));
  $("aiProgressPct").textContent = `${pct}%`;
  $("aiProgressStage").textContent = data.stage || "Выполняю...";
  $("aiProgressFill").style.width = `${pct}%`;

  const ul = $("aiProgressSteps");
  ul.textContent = "";
  const steps = Array.isArray(data.steps) ? data.steps : [];
  for (const st of steps) {
    const li = document.createElement("li");
    const state = st.state || "pending";
    li.className = `ai-step ${state}`;
    if (state === "done") {
      const ico = document.createElement("span");
      ico.textContent = "✓";
      li.appendChild(ico);
    } else if (state === "active") {
      const sp = document.createElement("span");
      sp.className = "ai-spinner";
      li.appendChild(sp);
    } else {
      const ico = document.createElement("span");
      ico.textContent = "○";
      li.appendChild(ico);
    }
    const txt = document.createElement("span");
    txt.textContent = String(st.text || "");
    li.appendChild(txt);
    ul.appendChild(li);
  }
}

function renderTgProgress(data) {
  const box = $("tgProgressBox");
  if (!box) return;
  box.classList.remove("hidden");
  const pct = Math.max(0, Math.min(100, Number(data.percent || 0)));
  $("tgProgressPct").textContent = `${pct}%`;
  $("tgProgressStage").textContent = data.stage || "Проверяю каналы...";
  $("tgProgressFill").style.width = `${pct}%`;
}

function renderTgDiscoverySummary(info) {
  const box = $("tgDiscoverySummary");
  if (!box || !info) return;
  box.textContent = "";
  const verified = Array.isArray(info.verified) ? info.verified : [];
  const rejectedCount = Number(info.rejected_count || 0);
  const isExpand = info.mode === "expand";

  const head = document.createElement("div");
  if (verified.length) {
    head.textContent = isExpand
      ? `Добавлено живых каналов: ${verified.length} (отсеяно недоступных: ${rejectedCount}).`
      : `Подобрано живых каналов: ${verified.length} (отсеяно недоступных: ${rejectedCount}).`;
  } else {
    head.textContent = `Новых живых каналов сверх текущего списка не найдено (отсеяно: ${rejectedCount}).`;
  }
  box.appendChild(head);

  if (verified.length) {
    const chips = document.createElement("div");
    chips.className = "tg-summary-chips";
    for (const ch of verified) {
      const sp = document.createElement("span");
      sp.className = "tg-chip";
      const uname = ch.username || "";
      const title = ch.title && ch.title !== `@${uname}` ? ` — ${ch.title}` : "";
      sp.textContent = `@${uname}${title}`;
      chips.appendChild(sp);
    }
    box.appendChild(chips);
  }
  box.classList.remove("hidden");
}

async function copyImprovedResume() {
  if (!currentImprovedResumeMd) {
    toast("Черновик улучшенного резюме пока пуст.");
    return;
  }
  const ok = await copyToClipboard(currentImprovedResumeMd);
  toast(ok ? "Улучшенное резюме скопировано!" : "Не удалось скопировать.");
}

function downloadImprovedResume() {
  if (!currentImprovedResumeMd) {
    toast("Черновик улучшенного резюме пока пуст.");
    return;
  }
  const pid = ($("profile_id").value || "resume").replace(/[^a-zA-Z0-9_-]+/g, "_");
  downloadTextFile(`improved_resume_${pid}.md`, currentImprovedResumeMd);
  toast(`Скачан файл improved_resume_${pid}.md`);
}

function openResumeRewritesDrawer() {
  const dock = $("resumeRewritesDock");
  const rewritesWrap = $("resumeRewritesWrap");
  const adviceWrap = $("resumeAdviceWrap");
  if (!dock || !rewritesWrap || !adviceWrap) return;

  const container = document.createElement("div");
  container.className = "stack-md";
  if (!rewritesWrap.classList.contains("hidden")) container.appendChild(rewritesWrap);
  if (!adviceWrap.classList.contains("hidden")) container.appendChild(adviceWrap);

  const rewritesCnt = $("resumeRewritesList") ? $("resumeRewritesList").children.length : 0;
  openDrawer({
    title: "Улучшения резюме",
    subtitle: rewritesCnt > 0 ? `Готовых блоков: ${rewritesCnt}` : "Рекомендации и экспорт",
    contentNode: container,
    onClose: () => {
      dock.appendChild(rewritesWrap);
      dock.appendChild(adviceWrap);
    },
  });
}

function renderAiRecommendations(payloadOrAdvice, editsList) {
  let autoApplied = [];
  let rewrites = [];
  let improvedMd = "";
  let advice = [];
  let edits = [];

  if (Array.isArray(payloadOrAdvice)) {
    advice = payloadOrAdvice.filter((x) => String(x || "").trim());
    edits = Array.isArray(editsList) ? editsList : [];
  } else if (payloadOrAdvice && typeof payloadOrAdvice === "object") {
    autoApplied = Array.isArray(payloadOrAdvice.auto_applied)
      ? payloadOrAdvice.auto_applied.filter((x) => String(x || "").trim())
      : [];
    rewrites = Array.isArray(payloadOrAdvice.resume_rewrites)
      ? payloadOrAdvice.resume_rewrites.filter((r) => r && String(r.ready_text || "").trim())
      : [];
    improvedMd = String(payloadOrAdvice.improved_resume_md || "").trim();
    advice = Array.isArray(payloadOrAdvice.resume_advice)
      ? payloadOrAdvice.resume_advice.filter((x) => String(x || "").trim())
      : [];
    edits = Array.isArray(payloadOrAdvice.suggested_edits) ? payloadOrAdvice.suggested_edits : [];
  }

  edits = edits.filter((e) => e && EDIT_FIELD_MAP[e.field] && String(e.value || "").trim());
  currentSuggestedEdits = edits;
  appliedEditIndexes = new Set();
  currentImprovedResumeMd = improvedMd;

  const panel = $("aiRecommendationsPanel");
  const autoWrap = $("autoAppliedWrap");
  const autoUl = $("autoAppliedList");
  const actionsBar = $("aiRecActionsBar");
  const openDrawerBtn = $("openRewritesDrawerBtn");
  const quickDlBtn = $("quickDownloadResumeBtn");
  const rewritesWrap = $("resumeRewritesWrap");
  const rewritesDiv = $("resumeRewritesList");
  const adviceWrap = $("resumeAdviceWrap");
  const adviceUl = $("resumeAdviceList");
  const editsWrap = $("suggestedEditsWrap");
  const editsDiv = $("suggestedEditsList");

  autoUl.textContent = "";
  rewritesDiv.textContent = "";
  adviceUl.textContent = "";
  editsDiv.textContent = "";

  if (!autoApplied.length && !rewrites.length && !improvedMd && !advice.length && !edits.length) {
    panel.classList.add("hidden");
    return;
  }

  if (autoApplied.length) {
    for (const item of autoApplied) {
      const li = document.createElement("li");
      li.textContent = String(item);
      autoUl.appendChild(li);
    }
    autoWrap.classList.remove("hidden");
  } else {
    autoWrap.classList.add("hidden");
  }

  $("copyFullResumeBtn").classList.toggle("hidden", !improvedMd);
  $("downloadFullResumeBtn").classList.toggle("hidden", !improvedMd);
  if (quickDlBtn) quickDlBtn.classList.toggle("hidden", !improvedMd);

  if (rewrites.length || improvedMd) {
    for (const rw of rewrites) {
      const card = document.createElement("div");
      card.className = "rewrite-card";

      const head = document.createElement("div");
      head.className = "rewrite-head";
      const title = document.createElement("div");
      title.className = "rewrite-title";
      title.textContent = rw.section || "Блок резюме";
      head.appendChild(title);

      const btns = document.createElement("div");
      btns.className = "rewrite-btns";

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "btn-ghost btn-sm";
      copyBtn.textContent = "📋 Копировать";
      copyBtn.addEventListener("click", async () => {
        const ok = await copyToClipboard(rw.ready_text);
        toast(ok ? `Блок «${rw.section}» скопирован!` : "Не удалось скопировать.");
      });
      btns.appendChild(copyBtn);

      if (rw.target_form_field === "about") {
        const applyBioBtn = document.createElement("button");
        applyBioBtn.type = "button";
        applyBioBtn.className = "btn-primary btn-sm";
        applyBioBtn.textContent = "⚡ Подставить в «О себе»";
        applyBioBtn.addEventListener("click", async () => {
          $("bio").value = rw.ready_text;
          flashField($("bio"));
          await saveSettings(false);
          toast("Поле «О себе» обновлено!");
        });
        btns.appendChild(applyBioBtn);
      }

      head.appendChild(btns);
      card.appendChild(head);

      if (rw.why) {
        const why = document.createElement("div");
        why.className = "rewrite-why";
        why.textContent = rw.why;
        card.appendChild(why);
      }

      const body = document.createElement("div");
      body.className = "rewrite-body";
      body.textContent = rw.ready_text;
      card.appendChild(body);
      rewritesDiv.appendChild(card);
    }
    rewritesWrap.classList.remove("hidden");
  } else {
    rewritesWrap.classList.add("hidden");
  }

  if (!rewrites.length && advice.length) {
    for (const tip of advice) {
      const li = document.createElement("li");
      li.textContent = String(tip);
      adviceUl.appendChild(li);
    }
    adviceWrap.classList.remove("hidden");
  } else {
    adviceWrap.classList.add("hidden");
  }

  const hasDrawerContent = Boolean(rewrites.length || improvedMd || advice.length);
  if (actionsBar && openDrawerBtn) {
    if (hasDrawerContent) {
      const totalCount = rewrites.length || advice.length;
      openDrawerBtn.textContent = totalCount > 0
        ? `✨ Открыть улучшения резюме (${totalCount})`
        : "✨ Открыть улучшенное резюме";
      actionsBar.classList.remove("hidden");
    } else {
      actionsBar.classList.add("hidden");
    }
  }

  if (edits.length) {
    edits.forEach((ed, idx) => {
      const card = document.createElement("div");
      card.className = "edit-card";
      card.dataset.editIdx = String(idx);

      const meta = document.createElement("div");
      meta.className = "edit-meta";
      const title = document.createElement("div");
      title.className = "edit-title";
      const lbl = document.createElement("span");
      lbl.textContent = ed.label || ed.field;
      const modeBadge = document.createElement("span");
      modeBadge.className = "edit-mode";
      modeBadge.textContent = ed.mode === "append" ? "добавить" : "заменить";
      title.appendChild(lbl);
      title.appendChild(modeBadge);
      meta.appendChild(title);

      if (ed.reason) {
        const reason = document.createElement("div");
        reason.className = "edit-reason";
        reason.textContent = ed.reason;
        meta.appendChild(reason);
      }

      const valBox = document.createElement("div");
      valBox.className = "edit-val";
      valBox.textContent = String(ed.value);
      meta.appendChild(valBox);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-secondary btn-sm";
      btn.textContent = "Применить";
      btn.addEventListener("click", () => applySuggestedEdit(idx, false));

      card.appendChild(meta);
      card.appendChild(btn);
      editsDiv.appendChild(card);
    });
    $("applyAllEditsBtn").disabled = false;
    $("applyAllEditsBtn").textContent = "Применить все правки";
    editsWrap.classList.remove("hidden");
  } else {
    editsWrap.classList.add("hidden");
  }

  panel.classList.remove("hidden");
}

function applySuggestedEdit(idx, silent = false) {
  const ed = currentSuggestedEdits[idx];
  if (!ed || appliedEditIndexes.has(idx)) return false;
  const spec = EDIT_FIELD_MAP[ed.field];
  if (!spec) return false;
  const el = $(spec.id);
  if (!el) return false;

  const newVal = String(ed.value || "").trim();
  if (!newVal) return false;

  if (ed.mode === "append" && spec.type === "list") {
    el.value = mergeUniqueCommaList(el.value, newVal);
  } else if (ed.mode === "append" && spec.type === "text") {
    const cur = String(el.value || "").trim();
    el.value = !cur ? newVal : (!cur.toLowerCase().includes(newVal.toLowerCase()) ? `${cur}\n${newVal}` : cur);
  } else {
    el.value = newVal;
  }

  flashField(el);
  if (ed.field === "min_score") updateMatchingScoreOption(el.value);
  appliedEditIndexes.add(idx);

  const card = $("suggestedEditsList").querySelector(`[data-edit-idx="${idx}"]`);
  if (card) {
    card.classList.add("applied");
    const btn = card.querySelector("button");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "✓ Применено";
    }
  }
  if (appliedEditIndexes.size >= currentSuggestedEdits.length) {
    $("applyAllEditsBtn").disabled = true;
    $("applyAllEditsBtn").textContent = "✓ Все правки применены";
  }
  if (!silent) toast(`Применена правка «${ed.label || ed.field}». Нажми «Сохранить настройки».`);
  return true;
}

function applyAllEdits() {
  let count = 0;
  for (let i = 0; i < currentSuggestedEdits.length; i++) {
    if (applySuggestedEdit(i, true)) count++;
  }
  if (count > 0) toast(`Применено правок: ${count}. Нажми «Сохранить настройки».`);
}

function applyProfileToForm(p, telegramChannels) {
  if (!p) return;
  $("profile_id").value = p.id || "imported_profile";
  lastSavedProfileId = $("profile_id").value;
  $("profile_name").value = p.name || "";
  $("language").value = p.language || "ru";
  $("bio").value = p.bio || "";
  if ($("email") && p.email) $("email").value = p.email;
  if ($("portfolio_url") && p.portfolio_url) $("portfolio_url").value = p.portfolio_url;
  if ($("telegram_contact") && p.telegram_contact) $("telegram_contact").value = p.telegram_contact;
  if ($("whatsapp_contact") && p.whatsapp_contact) $("whatsapp_contact").value = p.whatsapp_contact;
  if ($("languages_input") && p.languages && typeof p.languages === "object" && Object.keys(p.languages).length) {
    $("languages_input").value = formatLanguagesToTextarea(p.languages);
  }
  if ($("salary_expectation") && p.salary_expectation && !$("salary_expectation").value.trim()) $("salary_expectation").value = p.salary_expectation;
  if ($("honesty_rules") && p.honesty_rules && !$("honesty_rules").value.trim()) $("honesty_rules").value = p.honesty_rules;
  if ($("projects_bank") && p.projects_bank && !$("projects_bank").value.trim()) $("projects_bank").value = p.projects_bank;
  if (p.custom_instructions !== undefined && p.custom_instructions !== null) $("custom_instructions").value = p.custom_instructions;
  $("queries").value = (p.search && Array.isArray(p.search.queries) ? p.search.queries : []).join(", ");
  $("fulltext_queries").value = (p.search && Array.isArray(p.search.fulltext_queries) ? p.search.fulltext_queries : []).join(", ");
  $("stop_words_title").value = (p.search && Array.isArray(p.search.stop_words_title) ? p.search.stop_words_title : []).join(", ");
  $("remote_only").checked = Boolean(p.search && p.search.remote_only);
  $("allowed_office_cities").value = (p.search && Array.isArray(p.search.allowed_office_cities) ? p.search.allowed_office_cities : []).join(", ");
  $("min_salary").value = (p.search && p.search.min_salary !== null && p.search.min_salary !== undefined) ? p.search.min_salary : "";
  $("salary_currency").value = (p.search && p.search.salary_currency) || "RUB";
  updateMatchingScoreOption($("min_score").value);
  extraLists = {
    must_have: p.must_have || [],
    nice_to_have: p.nice_to_have || [],
    deal_breakers: p.deal_breakers || [],
    tg_keywords: (p.search && p.search.tg_keywords) || [],
  };
  currentFacts = normalizeFacts(p.facts);
  renderFactsPreview(currentFacts);
  if (Array.isArray(telegramChannels) && telegramChannels.length) {
    $("telegram_channels").value = telegramChannels.join(", ");
    flashField($("telegram_channels"));
  }
}

async function runAiSetup() {
  const btn = $("importResumeBtn");
  if (btn && btn.disabled) return;
  if (aiSetupPollTimer) {
    clearTimeout(aiSetupPollTimer);
    aiSetupPollTimer = null;
  }

  const saved = await saveSettings(false);
  if (!saved || !saved.ok) return;

  if (btn) btn.disabled = true;
  renderAiProgress({ percent: 5, stage: "Запускаю AI-настройку...", steps: [] });

  try {
    const payload = {
      form: readForm(),
      language: $("language").value,
      custom_instructions: $("custom_instructions").value,
    };
    const fileInputEl = $("resumeFile");
    const f = (fileInputEl && fileInputEl.files && fileInputEl.files[0]) || selectedResumeFile;
    if (f) {
      const buf = await f.arrayBuffer();
      const bytes = new Uint8Array(buf);
      const chunks = [];
      const CHUNK_SIZE = 8192;
      for (let i = 0; i < bytes.length; i += CHUNK_SIZE) {
        chunks.push(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK_SIZE)));
      }
      payload.filename = f.name;
      payload.content_b64 = btoa(chunks.join(""));
    }

    const startRes = await postJson("/api/ai-setup/start", payload);
    const taskId = startRes.task_id;
    if (!taskId) throw new Error("Сервер не вернул task_id.");

    const pollStep = async () => {
      try {
        const r = await fetch(`/api/ai-setup/status?task_id=${encodeURIComponent(taskId)}`);
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
        renderAiProgress(d);

        if (d.status === "running") {
          aiSetupPollTimer = setTimeout(pollStep, 400);
          return;
        }
        aiSetupPollTimer = null;
        if (btn) btn.disabled = false;

        if (d.status === "error") {
          toast("Ошибка: " + (d.error || "сбой AI-настройки"));
          await pollLogs();
          return;
        }

        const res = d.result || {};
        if (res.profile) applyProfileToForm(res.profile, res.telegram_channels);
        if (Array.isArray(res.profiles)) renderProfilesSelect(res.profiles, (res.profile && res.profile.id) || lastSavedProfileId);
        if (res.channels_info) renderTgDiscoverySummary(res.channels_info);
        renderAiRecommendations(res);
        const recPanel = $("aiRecommendationsPanel");
        if (recPanel && !recPanel.classList.contains("hidden")) {
          recPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
        toast(`Готово! Профиль настроен и сохранён.`);
        await pollLogs();
        if (typeof window._afterAiSetupResolve === "function") {
          const cb = window._afterAiSetupResolve;
          window._afterAiSetupResolve = null;
          cb(true);
        }
      } catch (err) {
        aiSetupPollTimer = null;
        if (btn) btn.disabled = false;
        toast("Ошибка опроса AI-задачи: " + err.message);
        if (typeof window._afterAiSetupResolve === "function") {
          const cb = window._afterAiSetupResolve;
          window._afterAiSetupResolve = null;
          cb(false);
        }
      }
    };

    aiSetupPollTimer = setTimeout(pollStep, 250);
  } catch (e) {
    if (btn) btn.disabled = false;
    $("aiProgressBox")?.classList.add("hidden");
    toast("Ошибка: " + e.message);
    if (typeof window._afterAiSetupResolve === "function") {
      const cb = window._afterAiSetupResolve;
      window._afterAiSetupResolve = null;
      cb(false);
    }
  }
}

async function runSimpleSetupAndStart() {
  const sBtn = $("simpleSetupAndRunBtn");
  const stBox = $("simpleRunStatusBox");
  if (sBtn && sBtn.disabled) return;
  if (sBtn) sBtn.disabled = true;

  if (stBox) {
    stBox.classList.remove("hidden");
    stBox.textContent = "⏳ Шаг 1/2: сохраняю настройки и проверяю резюме...";
  }

  try {
    const fileInputEl = $("resumeFile");
    const hasResumeFile = Boolean((fileInputEl && fileInputEl.files && fileInputEl.files[0]) || selectedResumeFile);
    const bioEmpty = !String($("bio").value || "").trim();

    if (hasResumeFile || bioEmpty) {
      if (stBox) {
        stBox.textContent = hasResumeFile
          ? "🧠 Шаг 1/2: ИИ разбирает резюме и настраивает поиск..."
          : "🧠 Шаг 1/2: ИИ настраивает фильтры по пожеланиям...";
      }
      const setupOk = await new Promise((resolve) => {
        window._afterAiSetupResolve = resolve;
        runAiSetup().catch(() => {
          window._afterAiSetupResolve = null;
          resolve(false);
        });
      });
      if (!setupOk) {
        if (stBox) stBox.textContent = "⚠️ Не удалось завершить AI-настройку — проверь ключ на вкладке 1.";
        if (sBtn) sBtn.disabled = false;
        return;
      }
    } else {
      const saved = await saveSettings(false);
      if (!saved || !saved.ok) {
        if (sBtn) sBtn.disabled = false;
        return;
      }
    }

    if (stBox) {
      stBox.textContent = "🚀 Шаг 2/2: собираю вакансии с площадок и оцениваю через ИИ...";
    }
    waitingSimpleSearchRun = true;
    const scope = $("simpleRunScope") ? $("simpleRunScope").value : "current";
    await runRadar(false, null, null, scope === "all_active");
  } catch (e) {
    waitingSimpleSearchRun = false;
    if (stBox) stBox.textContent = "Ошибка запуска: " + e.message;
    toast("Ошибка: " + e.message);
  } finally {
    if (sBtn) sBtn.disabled = false;
  }
}

async function runTgChannelsDiscovery(mode) {
  const matchBtn = $("matchTgBtn");
  const expandBtn = $("expandTgBtn");
  if (matchBtn.disabled || expandBtn.disabled) return;
  if (tgDiscoveryPollTimer) {
    clearTimeout(tgDiscoveryPollTimer);
    tgDiscoveryPollTimer = null;
  }

  matchBtn.disabled = true;
  expandBtn.disabled = true;
  renderTgProgress({
    percent: 10,
    stage: mode === "expand" ? "Ищу дополнительные каналы..." : "Подбираю каналы под профиль...",
  });

  try {
    const startRes = await postJson("/api/tg-channels/start", { mode, form: readForm() });
    const taskId = startRes.task_id;
    if (!taskId) throw new Error("Сервер не вернул task_id.");

    const pollTg = async () => {
      try {
        const r = await fetch(`/api/tg-channels/status?task_id=${encodeURIComponent(taskId)}`);
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
        renderTgProgress(d);

        if (d.status === "running") {
          tgDiscoveryPollTimer = setTimeout(pollTg, 400);
          return;
        }
        tgDiscoveryPollTimer = null;
        matchBtn.disabled = false;
        expandBtn.disabled = false;

        if (d.status === "error") {
          toast("Ошибка: " + (d.error || "сбой подбора каналов"));
          await pollLogs();
          return;
        }

        const res = d.result || {};
        if (Array.isArray(res.telegram_channels) && res.telegram_channels.length) {
          $("telegram_channels").value = res.telegram_channels.join(", ");
          flashField($("telegram_channels"));
        }
        renderTgDiscoverySummary(res);
        toast(`Живые каналы обновлены (+${Number(res.added_count || 0)}).`);
        await pollLogs();
      } catch (err) {
        tgDiscoveryPollTimer = null;
        matchBtn.disabled = false;
        expandBtn.disabled = false;
        toast("Ошибка проверки каналов: " + err.message);
      }
    };
    tgDiscoveryPollTimer = setTimeout(pollTg, 250);
  } catch (e) {
    matchBtn.disabled = false;
    expandBtn.disabled = false;
    $("tgProgressBox")?.classList.add("hidden");
    toast("Ошибка: " + e.message);
  }
}

/* ==========================================================================
   Общие утилиты копирования и форматирования
   ========================================================================== */

async function copyToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {}
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

function downloadTextFile(filename, content) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "gemini_brief.md";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function formatDateStamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `--- ${pad(d.getDate())}.${pad(d.getMonth() + 1)} ${pad(d.getHours())}:${pad(d.getMinutes())} ---`;
}

function renderContactsNode(contactsText) {
  const span = document.createElement("span");
  const raw = String(contactsText || "").trim();
  if (!raw) return span;
  const parts = raw.split(/(\s+|[,;]+)/);
  for (const part of parts) {
    if (!part) continue;
    const clean = part.replace(/[),.]+$/, "");
    const tail = part.slice(clean.length);
    if (/^https?:\/\//i.test(clean)) {
      const a = document.createElement("a");
      a.href = clean;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = clean;
      span.appendChild(a);
      if (tail) span.appendChild(document.createTextNode(tail));
    } else if (/^@[A-Za-z0-9_]{4,}$/.test(clean)) {
      const a = document.createElement("a");
      a.href = `https://t.me/${clean.slice(1)}`;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = clean;
      span.appendChild(a);
      if (tail) span.appendChild(document.createTextNode(tail));
    } else if (/^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/.test(clean)) {
      const a = document.createElement("a");
      a.href = `mailto:${clean}`;
      a.textContent = clean;
      span.appendChild(a);
      if (tail) span.appendChild(document.createTextNode(tail));
    } else {
      span.appendChild(document.createTextNode(part));
    }
  }
  return span;
}

/* ==========================================================================
   Вкладка 4: Вакансии — Master–Detail (Split-View), Письмо и Проверка работодателя
   ========================================================================== */

function getVacKey(vac) {
  if (!vac) return "";
  if (vac.id !== undefined && vac.id !== null && String(vac.id) !== "") return `id:${vac.id}`;
  if (vac.url) return `url:${vac.url}`;
  return `title:${vac.title || ""}|${vac.company || ""}`;
}

function findSelectedVacancy() {
  if (!vacItemsCache.length) return null;
  if (selectedVacancyKey) {
    const hit = vacItemsCache.find((v) => getVacKey(v) === selectedVacancyKey);
    if (hit) return hit;
  }
  return vacItemsCache[0];
}

function updateVacsBadge(count) {
  const b = $("vacsBadge");
  if (!b) return;
  const n = Number(count || 0);
  if (n > 0) {
    b.textContent = String(n);
    b.classList.remove("hidden");
  } else {
    b.classList.add("hidden");
  }
}

function updateModeButtons(activeMode, hasDb, hasDryRun) {
  const dbBtn = $("modeDbBtn");
  const dryBtn = $("modeDryBtn");
  if (dbBtn) {
    dbBtn.classList.toggle("active", activeMode === "db");
    dbBtn.textContent = hasDb ? "🗄 Боевая база (SQLite)" : "🗄 Боевая база (пусто)";
  }
  if (dryBtn) {
    dryBtn.classList.toggle("active", activeMode === "dry_run");
    dryBtn.textContent = hasDryRun ? "🧪 Последний тест (dry-run)" : "🧪 Последний тест (нет)";
  }
}

function renderMiniFunnelStrip(summary, newMatchingCount) {
  const s = summary && typeof summary === "object" ? summary : vacFunnelSummaryCache;
  vacFunnelSummaryCache = {
    new: Number(newMatchingCount ?? s.new ?? 0),
    applied: Number(s.applied || 0),
    interview: Number(s.interview || 0),
    offer: Number(s.offer || 0),
    in_progress: Number(s.in_progress ?? (Number(s.interview || 0) + Number(s.offer || 0))),
    archive: Number(s.archive ?? (Number(s.rejected || 0) + Number(s.irrelevant || 0))),
  };
  if ($("mfAppliedCnt")) $("mfAppliedCnt").textContent = String(vacFunnelSummaryCache.applied);
  if ($("mfInterviewCnt")) $("mfInterviewCnt").textContent = String(vacFunnelSummaryCache.interview);
  if ($("mfOfferCnt")) $("mfOfferCnt").textContent = String(vacFunnelSummaryCache.offer);

  const triageEl = $("simpleTriageProgress");
  if (triageEl) {
    if (vacStatusFilter === "new") {
      const rem = vacFunnelSummaryCache.new;
      triageEl.textContent = rem > 0 ? `Новых к разбору: ${rem}` : "🎉 Все новые разобраны";
    } else {
      triageEl.textContent = `Показано: ${vacItemsCache.length}`;
    }
  }
}

function jumpToFunnelTab(targetStatus) {
  const minScoreEl = $("vacMinScore");
  const isShowingAllScores = (vacCustomMinScore === 0) || (vacCustomMinScore === null && minScoreEl && minScoreEl.value === "0");
  if (vacAuditFilter === "flagged") {
    vacAuditFilter = isShowingAllScores ? "" : "passed";
  }
  if (uiMode === "simple") {
    if (targetStatus === "interview" || targetStatus === "offer") {
      vacStatusFilter = "in_progress";
    } else if (targetStatus === "rejected" || targetStatus === "irrelevant") {
      vacStatusFilter = "archive";
    } else {
      vacStatusFilter = targetStatus || "new";
    }
  } else {
    vacStatusFilter = targetStatus || "all";
  }
  loadVacancies(false);
}

function renderSimpleFunnelBar(counts) {
  const sBar = $("simpleFunnelBar");
  if (!sBar) return;
  sBar.textContent = "";
  const isFlaggedActive = vacAuditFilter === "flagged";
  const c = counts || {};
  const simpleCounts = {
    new: Number(c.new ?? vacFunnelSummaryCache.new ?? 0),
    applied: Number(c.applied ?? vacFunnelSummaryCache.applied ?? 0),
    in_progress: Number(c.interview || 0) + Number(c.offer || 0),
    archive: Number(c.rejected || 0) + Number(c.irrelevant || 0),
  };

  for (const def of SIMPLE_FUNNEL_DEFS) {
    const btn = document.createElement("button");
    btn.type = "button";
    const isActive = !isFlaggedActive && vacStatusFilter === def.key;
    btn.className = "funnel-chip" + (isActive ? " active" : "");
    btn.appendChild(document.createTextNode(def.label + " "));
    const cnt = document.createElement("span");
    cnt.className = "funnel-cnt tabular-nums";
    cnt.textContent = String(simpleCounts[def.key] || 0);
    btn.appendChild(cnt);
    btn.addEventListener("click", () => {
      if (vacAuditFilter === "flagged") {
        vacAuditFilter = "passed";
      }
      vacStatusFilter = def.key;
      // На вкладке «Новые» в Простом режиме показываем только неразобранные подходящие
      if (def.key === "new" && vacCustomMinScore === 0) {
        selectScoreChip("matching", false);
      }
      loadVacancies(false);
    });
    sBar.appendChild(btn);
  }
}

function renderFunnelBar(counts) {
  vacCountsCache = counts || {};
  renderSimpleFunnelBar(vacCountsCache);
  const bar = $("funnelBar");
  if (!bar) return;
  bar.textContent = "";
  const isFlaggedActive = vacAuditFilter === "flagged";
  const minScoreEl = $("vacMinScore");
  const isShowingAllScores = (vacCustomMinScore === 0) || (vacCustomMinScore === null && minScoreEl && minScoreEl.value === "0");

  for (const def of FUNNEL_DEFS) {
    const btn = document.createElement("button");
    btn.type = "button";
    const isActive = !isFlaggedActive && vacStatusFilter === def.key;
    btn.className = "funnel-chip" + (isActive ? " active" : "");
    const labelTxt = def.key === "all" ? (isShowingAllScores ? "Все" : "Подходящие") : def.label;
    btn.appendChild(document.createTextNode(labelTxt + " "));
    const cnt = document.createElement("span");
    cnt.className = "funnel-cnt tabular-nums";
    cnt.textContent = String(vacCountsCache[def.key] || 0);
    btn.appendChild(cnt);
    btn.addEventListener("click", () => {
      if (vacAuditFilter === "flagged") {
        vacAuditFilter = isShowingAllScores ? "" : "passed";
      }
      vacStatusFilter = def.key;
      loadVacancies(false);
    });
    bar.appendChild(btn);
  }
}

function syncSimpleFilterControls() {
  const srcMain = $("vacSourceFilter");
  const srcSimple = $("simpleVacSourceSelect");
  if (srcMain && srcSimple) {
    srcSimple.textContent = "";
    for (const opt of Array.from(srcMain.options)) {
      const o = document.createElement("option");
      o.value = opt.value;
      o.textContent = opt.value ? opt.textContent : "Все площадки";
      srcSimple.appendChild(o);
    }
    srcSimple.value = srcMain.value;
  }

  const sortSimple = $("simpleVacSortSelect");
  if (sortSimple) sortSimple.value = vacSort;

  const profSimple = $("simpleVacProfileSelect");
  if (profSimple && $("vacProfileFilter")) profSimple.value = $("vacProfileFilter").value;

  const minSel = $("vacMinScore");
  const activeKey = vacCustomMinScore !== null ? "__custom__" : (minSel ? minSel.value : "matching");
  const numVal = vacCustomMinScore !== null
    ? vacCustomMinScore
    : (activeKey === "matching" ? profileMinScore : Number(activeKey || 0));

  document.querySelectorAll("#simpleScoreChipsBar .score-chip").forEach((ch) => {
    ch.classList.toggle("active", ch.dataset.score === String(activeKey));
  });
  if ($("simpleScoreChipMatching")) $("simpleScoreChipMatching").textContent = `${profileMinScore}+`;
  if ($("simpleScoreRange")) $("simpleScoreRange").value = String(Math.max(0, Math.min(95, numVal)));
  if ($("simpleScoreValueLabel")) $("simpleScoreValueLabel").textContent = numVal > 0 ? `${numVal}%+` : "Все";

  const activeFiltersCount =
    (srcMain && srcMain.value ? 1 : 0)
    + (vacAuditFilter === "flagged" ? 1 : 0)
    + (activeKey !== "matching" ? 1 : 0)
    + (vacSort !== "urgent" ? 1 : 0);
  const badge = $("simpleFiltersActiveBadge");
  if (badge) {
    badge.textContent = String(activeFiltersCount);
    badge.classList.toggle("hidden", activeFiltersCount === 0);
  }
}

function onSimpleProfileFilterChange(val) {
  if ($("vacProfileFilter")) $("vacProfileFilter").value = val;
  onVacProfileFilterChange();
}

function onSimpleScoreSliderInput(val) {
  const num = Math.max(0, Math.min(100, Number(val || 0)));
  if ($("simpleScoreValueLabel")) $("simpleScoreValueLabel").textContent = num > 0 ? `${num}%+` : "Все";
  onScoreSliderInput(val);
}

function onSimpleSourceFilterChange(val) {
  if ($("vacSourceFilter")) $("vacSourceFilter").value = val;
  syncSimpleFilterControls();
  loadVacancies(false);
}

function onSimpleSortChange(val) {
  if ($("vacSortSelect")) $("vacSortSelect").value = val;
  onVacSortChange();
}

function resetSimpleFilters() {
  if ($("vacSourceFilter")) $("vacSourceFilter").value = "";
  if ($("vacSearchInput")) $("vacSearchInput").value = "";
  if ($("simpleVacSearchInput")) $("simpleVacSearchInput").value = "";
  if ($("vacSortSelect")) $("vacSortSelect").value = "urgent";
  vacSort = "urgent";
  vacAuditFilter = "passed";
  selectScoreChip("matching", false);
  syncSimpleFilterControls();
  closeSimpleFiltersPopover();
  loadVacancies(false);
}

async function triggerQuickCheckNow() {
  toast("🔄 Запускаю проверку свежих вакансий...");
  waitingSimpleSearchRun = true;
  await runRadar(false, null, null, false);
}

function updateSourceFilterOptions(sourcesList) {
  const sel = $("vacSourceFilter");
  if (!sel) return;
  const prev = sel.value;
  sel.textContent = "";
  const allOpt = document.createElement("option");
  allOpt.value = "";
  allOpt.textContent = "Площадка: Все";
  sel.appendChild(allOpt);
  for (const src of (sourcesList || [])) {
    const opt = document.createElement("option");
    opt.value = src;
    opt.textContent = src;
    sel.appendChild(opt);
  }
  if (prev && (sourcesList || []).includes(prev)) sel.value = prev;
  syncSimpleFilterControls();
}

function onVacSortChange() {
  const sel = $("vacSortSelect");
  const val = sel ? sel.value : "urgent";
  vacSort = ["urgent", "score", "newest"].includes(val) ? val : "urgent";
  saveStoredPref("jobradar_vac_sort", vacSort);
  loadVacancies(false);
}

function parseVacDate(raw) {
  const s = String(raw || "").trim();
  if (!s) return null;
  let iso = s.replace(" ", "T").replace(/([+-]\d{2})(\d{2})$/, "$1:$2");
  if (/^\d{4}-\d{2}-\d{2}$/.test(iso)) iso += "T00:00:00";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatRelativeFreshness(vac) {
  const raw = String(vac.published_at || vac.created_at || "").trim();
  const dt = parseVacDate(raw);
  if (!dt) return null;
  const diffMs = Date.now() - dt.getTime();
  const diffMins = Math.max(0, Math.floor(diffMs / 60000));
  const diffHours = Math.floor(diffMins / 60);
  const diffDays = Math.floor(diffHours / 24);
  const now = new Date();
  const sameDay = dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate();

  let shortText = "";
  let fullText = "";
  let hot = false;
  if (diffMins < 60) {
    shortText = diffMins <= 2 ? "сейчас" : `${diffMins}м`;
    fullText = diffMins <= 2 ? "только что" : `${diffMins} мин назад`;
    hot = true;
  } else if (diffHours < 24) {
    shortText = `${diffHours}ч`;
    fullText = `${diffHours} ч назад`;
    hot = diffHours <= 6;
  } else if (sameDay) {
    shortText = "сегодня";
    fullText = "сегодня";
    hot = true;
  } else if (diffDays === 1) {
    shortText = "вчера";
    fullText = "вчера";
  } else {
    shortText = `${diffDays}д`;
    fullText = `${diffDays} дн назад`;
  }
  return { shortText, text: fullText, title: `Опубликовано / добавлено: ${raw}`, hot };
}

function formatBreakdownTooltip(score, breakdown) {
  if (!breakdown || typeof breakdown !== "object") return "AI-оценка совпадения (0–100)";
  const hasAny = ["stack_tasks", "experience_level", "conditions_fit", "company_clarity"].some(
    (k) => breakdown[k] !== undefined && breakdown[k] !== null
  );
  if (!hasAny) return "AI-оценка совпадения (0–100)";
  const lines = [`AI-оценка: ${score}/100`];
  if (breakdown.stack_tasks !== undefined) lines.push(`• Стек и задачи: ${breakdown.stack_tasks}/25`);
  if (breakdown.experience_level !== undefined) lines.push(`• Опыт и пробелы: ${breakdown.experience_level}/25`);
  if (breakdown.conditions_fit !== undefined) lines.push(`• Условия и формат: ${breakdown.conditions_fit}/25`);
  if (breakdown.company_clarity !== undefined) lines.push(`• Ясность компании: ${breakdown.company_clarity}/25`);
  return lines.join("\n");
}

function setVacMode(mode) {
  vacMode = mode;
  loadVacancies(false);
}

async function openOutputDir() {
  try {
    const res = await postJson("/api/open-output", {});
    toast(`Открыта папка: ${res.path || "output/"}`);
  } catch (e) {
    toast("Ошибка открытия папки: " + e.message);
  }
}

function parseDeepAudit(raw) {
  if (!raw) return null;
  if (typeof raw === "object") return raw;
  try {
    const obj = JSON.parse(String(raw));
    return obj && typeof obj === "object" ? obj : null;
  } catch (_) {
    return null;
  }
}

function getVerdictDisplay(verdictKey, customLabel) {
  const key = ["clean", "suspicious", "high_risk"].includes(verdictKey) ? verdictKey : "";
  if (key === "clean") return { key, text: `✅ ${customLabel || "Надёжная"}` };
  if (key === "suspicious") return { key, text: `⚠️ ${customLabel || "Есть сомнения"}` };
  if (key === "high_risk") return { key, text: `⛔ ${customLabel || "Высокий риск"}` };
  return null;
}

function normalizeLetterCompare(text) {
  return String(text || "").replace(/\s+/g, " ").trim();
}

function getEffectiveCoverLetter(vac, savedAudit) {
  if (vac && vac.cover_letter !== undefined && vac.cover_letter !== null && String(vac.cover_letter).trim() !== "") {
    return String(vac.cover_letter);
  }
  if (savedAudit && savedAudit.honest_cover_letter) {
    return String(savedAudit.honest_cover_letter);
  }
  return "";
}

function autoResizeTextarea(ta) {
  if (!ta) return;
  ta.style.height = "auto";
  const nextHeight = Math.min(460, Math.max(150, ta.scrollHeight + 4));
  ta.style.height = `${nextHeight}px`;
}

/* Автосохранение отредактированного письма в vacancies.db */
async function persistCoverLetterNow(vac, newText, statusEl = null) {
  if (!vac) return false;
  const normalized = String(newText || "").replace(/\r\n/g, "\n").trim();
  const prevSaved = String(vac._lastSavedLetter ?? vac.cover_letter ?? "").replace(/\r\n/g, "\n").trim();
  if (normalized === prevSaved) {
    if (statusEl && normalized) {
      statusEl.className = "letter-save-status is-saved";
      statusEl.textContent = "Сохранено";
    }
    return true;
  }
  if (!normalized && !prevSaved) return true;

  if (statusEl) {
    statusEl.className = "letter-save-status is-saving";
    statusEl.textContent = "Сохранение...";
  }
  try {
    const res = await postJson("/api/vacancies/apply-letter", {
      id: vac.id ?? null,
      url: vac.url || "",
      cover_letter: normalized,
      allow_empty: true,
      silent: true,
      vacancy: vac,
    });
    if (res && res.vacancy) {
      Object.assign(vac, res.vacancy);
    } else {
      vac.cover_letter = normalized;
    }
    vac._lastSavedLetter = normalized;
    if (statusEl) {
      statusEl.className = "letter-save-status is-saved";
      statusEl.textContent = "✓ Сохранено";
    }
    return true;
  } catch (e) {
    if (statusEl) {
      statusEl.className = "letter-save-status is-err";
      statusEl.textContent = "Ошибка сохранения";
    }
    return false;
  }
}

function flushPendingLetterAutosave() {
  if (letterAutosaveTimer) {
    clearTimeout(letterAutosaveTimer);
    letterAutosaveTimer = null;
  }
  if (pendingLetterSaveState && pendingLetterSaveState.vac) {
    const { vac, getText, statusEl } = pendingLetterSaveState;
    pendingLetterSaveState = null;
    persistCoverLetterNow(vac, getText(), statusEl);
  }
}

const LETTER_PLACEHOLDER_RE = /\[(?:(?:НАПИСАТЬ|УКАЗАТЬ|ВСТАВИТЬ|ДОПИСАТЬ|УТОЧНИТЬ|ЗАПОЛНИТЬ|ССЫЛК\w*|EMAIL|ТЕЛЕФОН|КОНТАКТ\w*)[^\]]{0,160}|[А-ЯЁA-Z_]{4,}(?:[:\s][^\]]{0,140})?)\]/gi;
const NON_ASCII_EMAIL_RE = /[A-Za-zА-Яа-яЁё0-9._%+-]*[А-Яа-яЁё][A-Za-zА-Яа-яЁё0-9._%+-]*@[A-Za-zА-Яа-яЁё0-9.-]+\.[A-Za-zА-Яа-яЁё]{2,}|[A-Za-z0-9._%+-]+@[A-Za-zА-Яа-яЁё0-9.-]*[А-Яа-яЁё][A-Za-zА-Яа-яЁё0-9.-]*\.[A-Za-zА-Яа-яЁё]{2,}/g;

function findLetterPlaceholdersJs(text) {
  const src = String(text || "");
  if (!src) return [];
  const matches = src.match(LETTER_PLACEHOLDER_RE) || [];
  const out = [];
  const seen = new Set();
  for (const m of matches) {
    const clean = m.trim();
    const low = clean.toLowerCase();
    if (clean && !seen.has(low)) {
      seen.add(low);
      out.push(clean);
    }
  }
  return out;
}

function collectLetterLiveWarnings(vac, liveText, hasChecklist = false) {
  const text = String(liveText || "");
  const out = [];
  const seen = new Set();
  const add = (msg) => {
    const clean = String(msg || "").trim();
    const low = clean.toLowerCase();
    if (clean && !seen.has(low)) {
      seen.add(low);
      out.push(clean);
    }
  };

  const placeholders = findLetterPlaceholdersJs(text);
  for (const ph of placeholders) {
    if (ph.toLowerCase().includes("указать_email")) {
      add("Не заполнен email в тексте письма: [УКАЗАТЬ_EMAIL]");
    } else if (ph.toLowerCase().includes("написать от руки")) {
      add(`Нужно дописать вручную: ${ph}`);
    } else {
      add(`Незаполненная заглушка в тексте: ${ph}`);
    }
  }

  const badEmails = text.match(NON_ASCII_EMAIL_RE) || [];
  for (const em of badEmails) {
    add(`Некорректный email с кириллицей: «${em}»`);
  }

  const exclList = currentExcludedProjects.length
    ? currentExcludedProjects
    : parseCommaList($("excluded_projects_for_letters")?.value);
  const lowText = text.toLowerCase();
  for (const banned of exclList) {
    const bLow = String(banned || "").trim().toLowerCase();
    if (bLow && lowText.includes(bLow)) {
      add(`Упомянут запрещённый проект из бан-листа: «${banned}»`);
    }
  }

  const savedWarnings = Array.isArray(vac && vac.letter_warnings) ? vac.letter_warnings : [];
  for (const sw of savedWarnings) {
    const s = String(sw || "").trim();
    const sLow = s.toLowerCase();
    if (!s) continue;
    // Если пользователь уже убрал заглушки из текста вручную — не дублируем устаревшее предупреждение о заглушке
    if ((sLow.includes("заглушка") || sLow.includes("дописать вручную") || sLow.includes("[указать_email]")) && !placeholders.length) {
      continue;
    }
    if (sLow.includes("запрещённый проект из бан-листа") && !exclList.some((b) => lowText.includes(String(b || "").toLowerCase()))) {
      continue;
    }
    add(s);
  }

  const preSendIssues = out.slice();
  if (hasChecklist && vac && !vac._checklistVerified) {
    preSendIssues.push("Не отмечена проверка жёлтого чек-листа отклика перед отправкой");
  }
  return { letterWarnings: out, preSendIssues, placeholders };
}

async function performCopyAndOpenVacancy(vac, liveText, confirmBox, statusEl) {
  if (liveText) {
    if (letterAutosaveTimer) {
      clearTimeout(letterAutosaveTimer);
      letterAutosaveTimer = null;
      pendingLetterSaveState = null;
    }
    await persistCoverLetterNow(vac, liveText, statusEl);
  }
  let copied = false;
  if (liveText) {
    copied = await copyToClipboard(liveText);
  }
  if (vac.url && /^https?:\/\//i.test(vac.url)) {
    window.open(vac.url, "_blank", "noopener,noreferrer");
  }
  if (liveText) {
    toast(copied ? "Актуальное письмо скопировано, вакансия открыта!" : "Вакансия открыта (скопируй письмо кнопкой ниже).");
  } else {
    toast("Вакансия открыта в новой вкладке.");
  }
  const curStatus = vac.user_status || "new";
  if (confirmBox && (curStatus === "new" || curStatus === "saved")) {
    confirmBox.classList.remove("hidden");
  }
}

async function fastApplyVacancy(
  vac,
  getLiveLetterFn,
  confirmBox,
  statusEl,
  { hasChecklist = false, guardBox = null, letterEditor = null } = {}
) {
  const liveText = typeof getLiveLetterFn === "function" ? String(getLiveLetterFn() || "").trim() : "";
  const { preSendIssues, placeholders } = collectLetterLiveWarnings(vac, liveText, hasChecklist);

  if (preSendIssues.length > 0 && guardBox) {
    guardBox.textContent = "";
    const head = document.createElement("div");
    head.className = "letter-guard-title";
    head.textContent = "⚠️ Перед отправкой проверь или допиши письмо:";
    guardBox.appendChild(head);

    const ul = document.createElement("ul");
    ul.className = "letter-guard-list";
    for (const issue of preSendIssues) {
      const li = document.createElement("li");
      li.textContent = issue;
      ul.appendChild(li);
    }
    guardBox.appendChild(ul);

    const btns = document.createElement("div");
    btns.className = "btn-group";

    const fixBtn = document.createElement("button");
    fixBtn.type = "button";
    fixBtn.className = "btn-primary btn-sm";
    fixBtn.textContent = "✏️ Поправить текст";
    fixBtn.addEventListener("click", () => {
      guardBox.classList.add("hidden");
      if (letterEditor) {
        letterEditor.scrollIntoView({ behavior: "smooth", block: "center" });
        letterEditor.focus();
        if (placeholders.length) {
          const idx = letterEditor.value.indexOf(placeholders[0]);
          if (idx >= 0) {
            letterEditor.setSelectionRange(idx, idx + placeholders[0].length);
          }
        }
      }
    });
    btns.appendChild(fixBtn);

    const forceBtn = document.createElement("button");
    forceBtn.type = "button";
    forceBtn.className = "btn-secondary btn-sm";
    forceBtn.textContent = "⚡ Всё равно скопировать и открыть";
    forceBtn.addEventListener("click", async () => {
      guardBox.classList.add("hidden");
      await performCopyAndOpenVacancy(vac, liveText, confirmBox, statusEl);
    });
    btns.appendChild(forceBtn);

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "btn-ghost btn-sm";
    closeBtn.textContent = "Скрыть";
    closeBtn.addEventListener("click", () => guardBox.classList.add("hidden"));
    btns.appendChild(closeBtn);

    guardBox.appendChild(btns);
    guardBox.classList.remove("hidden");
    guardBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
    return;
  }

  if (guardBox) guardBox.classList.add("hidden");
  await performCopyAndOpenVacancy(vac, liveText, confirmBox, statusEl);
}

async function sendVacancyFeedback(vac, status, reason, learningOpts = null, opts = null) {
  const isUndoRestore = Boolean(opts && opts.isUndo);
  const prevStatus = String(vac.user_status || "new");
  const prevReason = String(vac.feedback_reason || "");
  const curIdx = vacItemsCache.findIndex((v) => getVacKey(v) === getVacKey(vac));
  const vKey = getVacKey(vac);

  const willLeaveCurrentTab =
    !isUndoRestore && (
      (vacStatusFilter === "new" && status !== "new")
      || (vacStatusFilter === "applied" && status !== "applied")
      || (vacStatusFilter === "in_progress" && !["interview", "offer"].includes(status))
      || (vacStatusFilter === "archive" && !["rejected", "irrelevant"].includes(status))
      || (!["all", "new", "applied", "in_progress", "archive"].includes(vacStatusFilter) && vacStatusFilter !== status)
    );

  // Плавный переход строки и выбор следующей карточки при быстром разборе
  if (willLeaveCurrentTab && curIdx >= 0) {
    const rowEl = document.querySelector(`.vac-row-item[data-vac-key="${CSS.escape ? CSS.escape(vKey) : vKey}"]`);
    if (rowEl) rowEl.classList.add("vac-row-leaving");
    const nextCandidate = vacItemsCache[curIdx + 1] || vacItemsCache[curIdx - 1] || null;
    selectedVacancyKey = nextCandidate ? getVacKey(nextCandidate) : "";
    simpleTriageAnimateNext = true;
    await new Promise((r) => setTimeout(r, 140));
  }

  try {
    const payload = {
      id: vac.id ?? null,
      url: vac.url || "",
      user_status: status,
      feedback_reason: reason !== undefined ? reason : null,
      vacancy: vac,
      mode: vacMode || "",
    };
    if (learningOpts && learningOpts.ruleText) {
      payload.learning_rule_text = learningOpts.ruleText;
      payload.save_learning_rule = Boolean(learningOpts.saveRule);
      payload.learning_rule_scope = learningOpts.scope || "all";
    }
    const res = await postJson("/api/vacancies/feedback", payload);
    if (res.vacancy) Object.assign(vac, res.vacancy);
    else {
      vac.user_status = status;
      if (reason !== undefined && reason !== null) vac.feedback_reason = reason;
    }
    if (typeof res.unreflected_feedback_count === "number") {
      updateReflectionCounterUI(res.unreflected_feedback_count, res.auto_reflection_threshold);
    }

    const showUndoToast = !isUndoRestore && (status === "irrelevant" || status === "applied") && prevStatus !== status;
    if (res.auto_reflection_triggered) {
      toast("🔄 Накопилось 5+ решений — в фоне запущено авто-осмысление правил AI!");
      setTimeout(() => loadLearningRulesForCurrentProfile(), 4500);
    } else if (res.learning_rule) {
      toast("🚫 Помечено «Не подходит» и сохранено правило для AI", {
        actionLabel: "↩ Отменить",
        durationMs: 5000,
        onAction: () => {
          selectedVacancyKey = vKey;
          sendVacancyFeedback(vac, prevStatus, prevReason, null, { isUndo: true });
        },
      });
      loadLearningRulesForCurrentProfile();
    } else if (showUndoToast) {
      const label = status === "applied" ? "Откликнулся" : "Не подходит";
      toast(`Отмечено «${label}»`, {
        actionLabel: "↩ Отменить",
        durationMs: 5000,
        onAction: () => {
          selectedVacancyKey = vKey;
          sendVacancyFeedback(vac, prevStatus, prevReason, null, { isUndo: true });
        },
      });
    } else if (isUndoRestore) {
      toast("↩ Действие отменено — карточка возвращена.");
    }

    if (res.counts || willLeaveCurrentTab) {
      await loadVacancies(false);
    } else {
      renderVacanciesWorkspace(vacItemsCache);
    }
    await pollLogs();
  } catch (e) {
    toast("Ошибка обновления статуса: " + e.message);
  }
}

async function saveVacancyDialog(vac, dialogText, notesText, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await postJson("/api/vacancies/dialog", {
      id: vac.id ?? null,
      url: vac.url || "",
      dialog_log: dialogText,
      user_notes: notesText,
      vacancy: vac,
    });
    if (res.vacancy) Object.assign(vac, res.vacancy);
    renderMasterListOnly(vacItemsCache);
    toast("Диалог и заметки сохранены в БД!");
    await pollLogs();
  } catch (e) {
    toast("Ошибка сохранения диалога: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function exportGeminiBrief(vac, dialogText, notesText, downloadMode, btn) {
  if (btn) btn.disabled = true;
  try {
    const res = await postJson("/api/vacancies/export-gemini", {
      id: vac.id ?? null,
      url: vac.url || "",
      vacancy: vac,
      dialog_log: dialogText,
      user_notes: notesText,
    });
    const md = res.markdown || "";
    if (!md) throw new Error("Пустой бриф.");
    if (downloadMode) {
      downloadTextFile(res.filename || "gemini_brief.md", md);
      toast(`Скачан файл ${res.filename || "gemini_brief.md"}`);
    } else {
      const copied = await copyToClipboard(md);
      toast(copied ? "Бриф для Gemini скопирован!" : "Не удалось скопировать.");
    }
  } catch (e) {
    toast("Ошибка экспорта брифа: " + e.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function updateMatchingScoreOption(scoreVal) {
  const num = Number(scoreVal);
  profileMinScore = Number.isFinite(num) && num >= 0 ? num : 65;
  const opt = $("vacMinScoreMatchingOpt");
  if (opt) opt.textContent = `Подходящие (>= ${profileMinScore})`;
  const chipMatch = $("scoreChipMatching");
  if (chipMatch) chipMatch.textContent = `${profileMinScore}+`;
  if (vacCustomMinScore === null && $("vacMinScore") && $("vacMinScore").value === "matching") {
    if ($("vacMinScoreRange")) $("vacMinScoreRange").value = String(Math.min(95, profileMinScore));
    if ($("vacMinScoreCustom")) $("vacMinScoreCustom").value = String(profileMinScore);
  }
}

async function generateVacancyLetter(vac, regenerate = false, btn = null) {
  flushPendingLetterAutosave();
  const origLabel = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Генерирую письмо...";
  }
  toast(regenerate ? "Перегенерирую сопроводительное письмо..." : "Генерирую письмо под вакансию...");
  try {
    const res = await postJson("/api/vacancies/generate-letter", {
      id: vac.id ?? null,
      url: vac.url || "",
      regenerate: Boolean(regenerate),
      vacancy: vac,
    });
    if (res && res.vacancy) {
      Object.assign(vac, res.vacancy);
    } else if (res && res.cover_letter) {
      vac.cover_letter = res.cover_letter;
      if (res.cover_letter_model) vac.cover_letter_model = res.cover_letter_model;
    }
    vac._lastSavedLetter = vac.cover_letter || "";
    const mShort = formatCoverLetterModelBadge(vac.cover_letter_model || (res && res.cover_letter_model) || "");
    const edCnt = Number((res && res.editor_passes) || 0);
    const extraInfo = mShort ? ` (${mShort}${edCnt > 0 ? `, редактор ×${edCnt}` : ""})` : "";
    toast((regenerate ? "Письмо перегенерировано" : "Сопроводительное письмо готово") + extraInfo + "!");
    renderVacanciesWorkspace(vacItemsCache);
    await refreshDeadProviderStatuses();
    await pollLogs();
  } catch (e) {
    toast("Ошибка генерации письма: " + e.message);
    if (btn) {
      btn.disabled = false;
      btn.textContent = origLabel;
    }
    await refreshDeadProviderStatuses();
    await pollLogs();
  }
}

async function runDeepAudit(vac, btn) {
  flushPendingLetterAutosave();
  const prevLabel = btn ? btn.textContent : "🔍 Глубокая проверка работодателя и вакансии";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ Проверяю компанию и вакансию...";
  }
  toast("Запущена глубокая проверка работодателя и вакансии (5–10 сек)...");
  try {
    const res = await postJson("/api/vacancies/deep-check", {
      id: vac.id ?? null,
      url: vac.url || "",
      vacancy: vac,
    });
    if (res.vacancy) {
      Object.assign(vac, res.vacancy);
    } else if (res.audit) {
      vac.deep_audit_json = JSON.stringify(res.audit);
    }
    vac._manualRecheck = true;
    toast(`Проверка завершена: ${(res.audit && res.audit.verdict_label) || "готово"}`);
    renderVacanciesWorkspace(vacItemsCache);
    const auditEl = document.querySelector(".detail-audit-section");
    if (auditEl) auditEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    await refreshDeadProviderStatuses();
    await pollLogs();
  } catch (e) {
    toast("Ошибка глубокой проверки: " + e.message);
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
    await refreshDeadProviderStatuses();
    await pollLogs();
  }
}

async function applyAuditLetter(vac, letterText, btn, modelTag = "") {
  if (!letterText) return;
  if (btn) btn.disabled = true;
  try {
    const res = await postJson("/api/vacancies/apply-letter", {
      id: vac.id ?? null,
      url: vac.url || "",
      cover_letter: letterText,
      cover_letter_model: String(modelTag || "").trim(),
      vacancy: vac,
    });
    if (res.vacancy) Object.assign(vac, res.vacancy);
    else vac.cover_letter = letterText;
    vac._lastSavedLetter = letterText;
    vac._manualRecheck = false;
    toast("Черновик письма заменён новым вариантом!");
    renderVacanciesWorkspace(vacItemsCache);
    await pollLogs();
  } catch (e) {
    toast("Ошибка замены письма: " + e.message);
    if (btn) btn.disabled = false;
  }
}

/* Выделение и навигация по левой колонке списка */
function selectVacancy(vac, scrollRowIntoView = false) {
  if (!vac) return;
  const newKey = getVacKey(vac);
  if (newKey !== selectedVacancyKey) {
    flushPendingLetterAutosave();
    selectedVacancyKey = newKey;
  }
  const listEl = $("vacanciesList");
  if (listEl) {
    listEl.querySelectorAll(".vac-row-item").forEach((el) => {
      const isMatch = el.dataset.vacKey === selectedVacancyKey;
      el.classList.toggle("is-selected", isMatch);
      if (isMatch && scrollRowIntoView) {
        el.scrollIntoView({ block: "nearest" });
      }
    });
  }
  renderVacancyCard(vac);
}

function stepVacancySelection(delta) {
  if (!vacItemsCache.length) return;
  let curIdx = vacItemsCache.findIndex((v) => getVacKey(v) === selectedVacancyKey);
  if (curIdx < 0) curIdx = 0;
  const nextIdx = Math.max(0, Math.min(vacItemsCache.length - 1, curIdx + delta));
  if (nextIdx === curIdx && selectedVacancyKey) return;
  selectVacancy(vacItemsCache[nextIdx], true);
}

function renderVacancyMasterRow(vac, isSelected) {
  const row = document.createElement("div");
  const curStatus = vac.user_status || "new";
  const savedAudit = parseDeepAudit(vac.deep_audit_json);
  const auditVerdict = (savedAudit && savedAudit.verdict) || vac.audit_verdict || "";
  const vKey = getVacKey(vac);

  row.className = "vac-row-item"
    + (isSelected ? " is-selected" : "")
    + (curStatus === "irrelevant" ? " is-irrelevant" : "");
  row.dataset.vacKey = vKey;
  row.tabIndex = 0;

  const score = Number(vac.score || 0);
  const scoreCls = score >= 80 ? "score-high" : (score >= 60 ? "score-mid" : "score-low");
  const sq = document.createElement("div");
  sq.className = `score-sq ${scoreCls}`;
  sq.textContent = String(score);
  row.appendChild(sq);

  const main = document.createElement("div");
  main.className = "vac-row-main";

  const top = document.createElement("div");
  top.className = "vac-row-top";

  const titleEl = document.createElement("div");
  titleEl.className = "vac-row-title";
  titleEl.textContent = vac.title || "Без названия";
  titleEl.title = vac.title || "";
  top.appendChild(titleEl);

  const icons = document.createElement("div");
  icons.className = "vac-row-icons";

  const rawChecklist = Array.isArray(vac.apply_checklist) && vac.apply_checklist.length
    ? vac.apply_checklist
    : ((savedAudit && Array.isArray(savedAudit.application_requirements)) ? savedAudit.application_requirements : []);
  const hasChecklist = Boolean(vac.has_apply_checklist) || rawChecklist.some((x) => String(x || "").trim());

  if (hasChecklist) {
    const clTag = document.createElement("span");
    clTag.className = "mini-tag mini-tag-cl";
    clTag.textContent = "📋";
    clTag.title = CHECKLIST_TOOLTIP_LABEL;
    icons.appendChild(clTag);
  }

  if (Boolean(vac.has_test)) {
    const testTag = document.createElement("span");
    testTag.className = "mini-tag mini-tag-test";
    testTag.textContent = "📝";
    testTag.title = "Анкета при отклике";
    icons.appendChild(testTag);
  }

  const rowLetterWarns = collectLetterLiveWarnings(vac, getEffectiveCoverLetter(vac, savedAudit), false).letterWarnings;
  if (rowLetterWarns.length > 0) {
    const lwTag = document.createElement("span");
    lwTag.className = "mini-tag mini-tag-warn";
    lwTag.textContent = "✉️!";
    lwTag.title = `Предупреждения в письме (${rowLetterWarns.length}): ${rowLetterWarns[0]}`;
    icons.appendChild(lwTag);
  }

  if (auditVerdict === "high_risk") {
    const rTag = document.createElement("span");
    rTag.className = "mini-tag mini-tag-risk";
    rTag.textContent = "⛔";
    rTag.title = "Высокий риск";
    icons.appendChild(rTag);
  } else if (auditVerdict === "suspicious") {
    const wTag = document.createElement("span");
    wTag.className = "mini-tag mini-tag-warn";
    wTag.textContent = "⚠️";
    wTag.title = "Есть сомнения";
    icons.appendChild(wTag);
  } else if (auditVerdict === "clean" && savedAudit && (savedAudit.manual_recheck || savedAudit.employer_summary)) {
    const okTag = document.createElement("span");
    okTag.className = "mini-tag-clean";
    okTag.textContent = "✓";
    okTag.title = "Работодатель и вакансия проверены";
    icons.appendChild(okTag);
  }

  if (STATUS_MINI_ICON[curStatus]) {
    const stIco = document.createElement("span");
    stIco.textContent = STATUS_MINI_ICON[curStatus];
    stIco.title = STATUS_LABEL_MAP[curStatus] || curStatus;
    icons.appendChild(stIco);
  }

  if (curStatus !== "irrelevant") {
    const skipBtn = document.createElement("button");
    skipBtn.type = "button";
    skipBtn.className = "row-quick-skip";
    skipBtn.textContent = "🚫";
    skipBtn.title = "Быстро отправить в «Мимо»";
    skipBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      sendVacancyFeedback(vac, "irrelevant", "Быстрый пропуск");
    });
    icons.appendChild(skipBtn);
  }

  top.appendChild(icons);
  main.appendChild(top);

  const sub = document.createElement("div");
  sub.className = "vac-row-sub";

  const compEl = document.createElement("span");
  compEl.className = "vac-row-company";
  compEl.textContent = vac.company || "Компания не указана";
  sub.appendChild(compEl);

  const salStr = String(vac.salary || "").trim();
  if (salStr && salStr !== "Не указана" && salStr !== "См. пост" && salStr !== "См. описание") {
    const salEl = document.createElement("span");
    salEl.className = "vac-row-sal tabular-nums";
    salEl.textContent = salStr;
    sub.appendChild(salEl);
  }

  const fresh = formatRelativeFreshness(vac);
  const srcShort = String(vac.source || "").replace(/^tg:@/, "@");
  const tailParts = [];
  if (srcShort) tailParts.push(srcShort);
  if (fresh) tailParts.push(fresh.shortText);

  if (tailParts.length) {
    const tailEl = document.createElement("span");
    tailEl.className = "vac-row-meta-tail" + (fresh && fresh.hot ? " is-hot" : "");
    tailEl.textContent = tailParts.join(" · ");
    if (fresh) tailEl.title = fresh.title;
    sub.appendChild(tailEl);
  }

  main.appendChild(sub);
  row.appendChild(main);

  row.addEventListener("click", () => selectVacancy(vac, false));
  row.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      selectVacancy(vac, false);
    }
  });

  return row;
}

function buildVacancyDialogBody(vac) {
  const dBody = document.createElement("div");
  dBody.className = "vac-dialog-body";

  const notesLbl = document.createElement("label");
  notesLbl.textContent = "Личные заметки (условия, вилка, впечатления, дедлайны)";
  const notesTa = document.createElement("textarea");
  notesTa.rows = 2;
  notesTa.placeholder = "Например: вилка 110к на руки, созвон в четверг...";
  notesTa.value = vac.user_notes || "";
  dBody.appendChild(notesLbl);
  dBody.appendChild(notesTa);

  const dlgLbl = document.createElement("label");
  dlgLbl.textContent = "Переписка с работодателем / HR";
  const dlgTa = document.createElement("textarea");
  dlgTa.rows = 5;
  dlgTa.placeholder = "Вставляй сюда сообщения HR и свои ответы или загрузи .txt / .md...";
  dlgTa.value = vac.dialog_log || "";
  dBody.appendChild(dlgLbl);
  dBody.appendChild(dlgTa);

  const tools = document.createElement("div");
  tools.className = "vac-dialog-tools";

  const stampBtn = document.createElement("button");
  stampBtn.type = "button";
  stampBtn.className = "btn-ghost btn-sm";
  stampBtn.textContent = "+ Метка даты";
  stampBtn.addEventListener("click", () => {
    const stamp = formatDateStamp();
    const cur = dlgTa.value;
    const prefix = cur && !cur.endsWith("\n") ? "\n\n" : (cur ? "\n" : "");
    dlgTa.value = `${cur}${prefix}${stamp}\n`;
    dlgTa.focus();
  });
  tools.appendChild(stampBtn);

  const fileInput = document.createElement("input");
  fileInput.type = "file";
  fileInput.accept = ".txt,.md,.log";
  fileInput.className = "hidden";
  fileInput.addEventListener("change", () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const txt = String(reader.result || "").trim();
      if (!txt) return;
      const cur = dlgTa.value.trim();
      const sep = cur ? "\n\n" : "";
      dlgTa.value = `${cur}${sep}--- Импорт из ${file.name} ---\n${txt}`;
      toast(`Загружено в диалог: ${file.name}. Нажми «Сохранить».`);
      fileInput.value = "";
    };
    reader.readAsText(file, "utf-8");
  });

  const uploadBtn = document.createElement("button");
  uploadBtn.type = "button";
  uploadBtn.className = "btn-ghost btn-sm";
  uploadBtn.textContent = "📂 Загрузить файл";
  uploadBtn.addEventListener("click", () => fileInput.click());
  tools.appendChild(uploadBtn);
  tools.appendChild(fileInput);

  const saveDlgBtn = document.createElement("button");
  saveDlgBtn.type = "button";
  saveDlgBtn.className = "btn-primary btn-sm";
  saveDlgBtn.textContent = "💾 Сохранить заметки и диалог";
  saveDlgBtn.addEventListener("click", () => saveVacancyDialog(vac, dlgTa.value, notesTa.value, saveDlgBtn));
  tools.appendChild(saveDlgBtn);

  const geminiBtn = document.createElement("button");
  geminiBtn.type = "button";
  geminiBtn.className = "btn-secondary btn-sm";
  geminiBtn.textContent = "🤖 Бриф для Gemini";
  geminiBtn.addEventListener("click", () => exportGeminiBrief(vac, dlgTa.value, notesTa.value, false, geminiBtn));
  tools.appendChild(geminiBtn);

  const dlBriefBtn = document.createElement("button");
  dlBriefBtn.type = "button";
  dlBriefBtn.className = "btn-ghost btn-sm";
  dlBriefBtn.textContent = "⬇ Скачать .md";
  dlBriefBtn.addEventListener("click", () => exportGeminiBrief(vac, dlgTa.value, notesTa.value, true, dlBriefBtn));
  tools.appendChild(dlBriefBtn);

  dBody.appendChild(tools);
  return dBody;
}

function renderDeepAuditBlock(vac, savedAudit) {
  const sec = document.createElement("div");
  sec.className = "detail-section detail-audit-section";

  const auditVerdict = (savedAudit && savedAudit.verdict) || vac.audit_verdict || "";
  const vDisplay = getVerdictDisplay(auditVerdict, savedAudit && savedAudit.verdict_label);
  const isDeepEmployerDone = Boolean(savedAudit && (savedAudit.manual_recheck || savedAudit.employer_summary));

  const head = document.createElement("div");
  head.className = "detail-sec-head";

  const titleWrap = document.createElement("h3");
  titleWrap.className = "detail-sec-title";
  titleWrap.textContent = "🏢 Проверка работодателя, рисков и сверка с резюме";
  if (vDisplay) {
    const vBadge = document.createElement("span");
    vBadge.className = `verdict-badge verdict-${vDisplay.key}`;
    vBadge.textContent = vDisplay.text;
    titleWrap.appendChild(vBadge);
  }
  head.appendChild(titleWrap);

  const metaNote = document.createElement("span");
  metaNote.className = "letter-save-status";
  if (isDeepEmployerDone) {
    metaNote.textContent = savedAudit.checked_at
      ? `Глубокая проверка · ${savedAudit.checked_at.replace("T", " ").slice(0, 16)}`
      : "Глубокая проверка выполнена";
  } else if (savedAudit) {
    metaNote.textContent = "Базовая предпроверка (жми «🔍 Глубокая проверка работодателя» выше для досье компании)";
  } else {
    metaNote.textContent = "Ещё не проверялась";
  }
  head.appendChild(metaNote);
  sec.appendChild(head);

  if (!savedAudit && !vac.pros && !vac.cons && !vac.red_flags) {
    const emptyHint = document.createElement("div");
    emptyHint.className = "hint";
    emptyHint.textContent = "Нажми кнопку «🔍 Глубокая проверка работодателя и вакансии» в шапке выше — радар соберёт карточку компании, проверит надёжность, плюсы/риски, честное совпадение с резюме и подготовит вопросы для HR.";
    sec.appendChild(emptyHint);
    return sec;
  }

  // Бейджи реального досье работодателя (верификация HH, ИТ-аккредитация, сайт, открытые вакансии)
  const empInfo = (savedAudit && savedAudit.employer_info && typeof savedAudit.employer_info === "object")
    ? savedAudit.employer_info
    : null;
  if (empInfo && Object.keys(empInfo).length > 0) {
    const badgesRow = document.createElement("div");
    badgesRow.className = "employer-badges-row";
    if (empInfo.trusted === true) {
      const p = document.createElement("span");
      p.className = "emp-pill emp-pill-ok";
      p.textContent = "✓ Проверенный работодатель на площадке";
      badgesRow.appendChild(p);
    } else if (empInfo.trusted === false) {
      const p = document.createElement("span");
      p.className = "emp-pill";
      p.textContent = "Без галочки верификации";
      badgesRow.appendChild(p);
    }
    if (empInfo.accredited_it === true) {
      const p = document.createElement("span");
      p.className = "emp-pill emp-pill-ok";
      p.textContent = "🏛 ИТ-аккредитация";
      badgesRow.appendChild(p);
    }
    if (typeof empInfo.open_vacancies === "number") {
      const p = document.createElement("span");
      p.className = "emp-pill tabular-nums";
      p.textContent = `Активных вакансий: ${empInfo.open_vacancies}`;
      badgesRow.appendChild(p);
    }
    if (empInfo.area) {
      const p = document.createElement("span");
      p.className = "emp-pill";
      p.textContent = `📍 ${empInfo.area}`;
      badgesRow.appendChild(p);
    }
    if (Array.isArray(empInfo.industries) && empInfo.industries.length) {
      const p = document.createElement("span");
      p.className = "emp-pill";
      p.textContent = empInfo.industries.slice(0, 2).join(" · ");
      badgesRow.appendChild(p);
    }
    if (empInfo.site_url && /^https?:\/\//i.test(empInfo.site_url)) {
      const a = document.createElement("a");
      a.className = "emp-pill";
      a.href = empInfo.site_url;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.textContent = `🌐 ${empInfo.site_url.replace(/^https?:\/\/(www\.)?/i, "").replace(/\/$/, "")} ↗`;
      badgesRow.appendChild(a);
    }
    if (badgesRow.children.length > 0) sec.appendChild(badgesRow);
  }

  // Вердикт по компании + трезвый разбор вакансии
  const empSummary = savedAudit && savedAudit.employer_summary ? String(savedAudit.employer_summary).trim() : "";
  const realityCheck = savedAudit && savedAudit.reality_check ? String(savedAudit.reality_check).trim() : "";
  if (empSummary || realityCheck) {
    const summaryGrid = document.createElement("div");
    summaryGrid.className = empSummary && realityCheck ? "audit-two-col" : "stack-md";
    if (empSummary) {
      const box = document.createElement("div");
      box.className = "audit-card-subtle";
      const st = document.createElement("div");
      st.className = "audit-sub-title";
      st.textContent = "🏢 О работодателе и бизнесе";
      const pr = document.createElement("div");
      pr.className = "audit-prose";
      pr.textContent = empSummary;
      box.appendChild(st);
      box.appendChild(pr);
      summaryGrid.appendChild(box);
    }
    if (realityCheck) {
      const box = document.createElement("div");
      box.className = "audit-card-subtle";
      const st = document.createElement("div");
      st.className = "audit-sub-title";
      st.textContent = "🔎 Суть роли и реальность условий";
      const pr = document.createElement("div");
      pr.className = "audit-prose";
      pr.textContent = realityCheck;
      box.appendChild(st);
      box.appendChild(pr);
      summaryGrid.appendChild(box);
    }
    sec.appendChild(summaryGrid);
  }

  // Плюсы и Риски / минусы (2 аккуратные колонки)
  const positives = [];
  if (savedAudit && Array.isArray(savedAudit.employer_positives)) {
    for (const p of savedAudit.employer_positives) {
      if (String(p || "").trim()) positives.push(String(p).trim());
    }
  }
  if (vac.pros && vac.pros !== "—" && !positives.length) {
    positives.push(String(vac.pros).trim());
  }

  const risks = [];
  if (savedAudit && Array.isArray(savedAudit.red_flags)) {
    for (const rf of savedAudit.red_flags) {
      if (String(rf || "").trim()) risks.push(String(rf).trim());
    }
  }
  if (vac.red_flags && !risks.length) {
    risks.push(String(vac.red_flags).trim());
  }
  if (vac.cons && vac.cons !== "—") {
    const cStr = String(vac.cons).trim();
    if (cStr && !risks.some((r) => r.toLowerCase() === cStr.toLowerCase())) {
      risks.push(cStr);
    }
  }

  if (positives.length || risks.length) {
    const prGrid = document.createElement("div");
    prGrid.className = "audit-two-col";

    const posBox = document.createElement("div");
    posBox.className = "audit-card-subtle";
    const posTitle = document.createElement("div");
    posTitle.className = "audit-sub-title";
    posTitle.textContent = "✅ Сильные стороны и плюсы";
    posBox.appendChild(posTitle);
    if (positives.length) {
      const ul = document.createElement("ul");
      ul.className = "audit-list audit-positives";
      for (const item of positives) {
        const li = document.createElement("li");
        li.textContent = item;
        ul.appendChild(li);
      }
      posBox.appendChild(ul);
    } else {
      const m = document.createElement("div");
      m.className = "hint";
      m.textContent = "Явных преимуществ сверх базового описания не выделено.";
      posBox.appendChild(m);
    }
    prGrid.appendChild(posBox);

    const riskBox = document.createElement("div");
    riskBox.className = "audit-card-subtle";
    const riskTitle = document.createElement("div");
    riskTitle.className = "audit-sub-title";
    riskTitle.textContent = "🚩 Риски, флаги и нюансы";
    riskBox.appendChild(riskTitle);
    if (risks.length) {
      const ul = document.createElement("ul");
      ul.className = "audit-list audit-flags";
      for (const item of risks) {
        const li = document.createElement("li");
        li.textContent = item;
        ul.appendChild(li);
      }
      riskBox.appendChild(ul);
    } else {
      const m = document.createElement("div");
      m.className = "hint";
      m.textContent = "Подозрительных признаков или стоп-факторов не обнаружено.";
      riskBox.appendChild(m);
    }
    prGrid.appendChild(riskBox);
    sec.appendChild(prGrid);
  }

  // 4-осевой рубрикатор оценки
  const breakdown = savedAudit && savedAudit.score_breakdown && typeof savedAudit.score_breakdown === "object"
    ? savedAudit.score_breakdown
    : null;
  if (breakdown && ["stack_tasks", "experience_level", "conditions_fit", "company_clarity"].some((k) => breakdown[k] !== undefined)) {
    const bdGrid = document.createElement("div");
    bdGrid.className = "breakdown-inline";
    const axes = [
      ["Стек и задачи", breakdown.stack_tasks],
      ["Опыт и уровень", breakdown.experience_level],
      ["Условия и формат", breakdown.conditions_fit],
      ["Ясность компании", breakdown.company_clarity],
    ];
    for (const [lbl, val] of axes) {
      if (val === undefined || val === null) continue;
      const cell = document.createElement("div");
      cell.className = "breakdown-cell";
      const l = document.createElement("div");
      l.className = "breakdown-lbl";
      l.textContent = lbl;
      const v = document.createElement("div");
      v.className = "breakdown-val";
      v.textContent = `${val} / 25`;
      cell.appendChild(l);
      cell.appendChild(v);
      bdGrid.appendChild(cell);
    }
    sec.appendChild(bdGrid);
  }

  // Честная сверка с резюме + Вопросы для HR
  const honestFit = (savedAudit && Array.isArray(savedAudit.honest_fit))
    ? savedAudit.honest_fit.filter((x) => String(x || "").trim())
    : [];
  const hrQuestions = (savedAudit && Array.isArray(savedAudit.questions_for_hr))
    ? savedAudit.questions_for_hr.filter((x) => String(x || "").trim())
    : [];

  if (honestFit.length || hrQuestions.length) {
    const fitHrGrid = document.createElement("div");
    fitHrGrid.className = honestFit.length && hrQuestions.length ? "audit-two-col" : "stack-md";

    if (honestFit.length) {
      const fitBox = document.createElement("div");
      fitBox.className = "audit-card-subtle";
      const st = document.createElement("div");
      st.className = "audit-sub-title";
      st.textContent = "⚖️ Честная сверка с профилем";
      const ul = document.createElement("ul");
      ul.className = "audit-list";
      for (const item of honestFit) {
        const li = document.createElement("li");
        li.textContent = String(item);
        ul.appendChild(li);
      }
      fitBox.appendChild(st);
      fitBox.appendChild(ul);
      fitHrGrid.appendChild(fitBox);
    }

    if (hrQuestions.length) {
      const qBox = document.createElement("div");
      qBox.className = "audit-card-subtle";
      const qHead = document.createElement("div");
      qHead.className = "detail-sec-head";
      const st = document.createElement("div");
      st.className = "audit-sub-title";
      st.textContent = "❓ Вопросы для HR на собеседование";
      const copyQBtn = document.createElement("button");
      copyQBtn.type = "button";
      copyQBtn.className = "btn-ghost btn-sm";
      copyQBtn.textContent = "📋 Копировать";
      copyQBtn.addEventListener("click", async () => {
        const txt = hrQuestions.map((q, i) => `${i + 1}. ${q}`).join("\n");
        const ok = await copyToClipboard(txt);
        toast(ok ? "Вопросы для HR скопированы!" : "Не удалось скопировать.");
      });
      qHead.appendChild(st);
      qHead.appendChild(copyQBtn);
      const ul = document.createElement("ul");
      ul.className = "audit-list";
      for (const q of hrQuestions) {
        const li = document.createElement("li");
        li.textContent = String(q);
        ul.appendChild(li);
      }
      qBox.appendChild(qHead);
      qBox.appendChild(ul);
      fitHrGrid.appendChild(qBox);
    }

    sec.appendChild(fitHrGrid);
  }

  // Если после ручной глубокой перепроверки сгенерирован обновлённый вариант письма
  const auditLetter = savedAudit ? String(savedAudit.honest_cover_letter || "").trim() : "";
  const currentLetter = String(vac.cover_letter || "").trim();
  if (
    Boolean((savedAudit && savedAudit.manual_recheck) || vac._manualRecheck)
    && auditLetter
    && currentLetter
    && normalizeLetterCompare(auditLetter) !== normalizeLetterCompare(currentLetter)
  ) {
    const offer = document.createElement("div");
    offer.className = "recheck-letter-offer";
    const oHead = document.createElement("div");
    oHead.className = "detail-sec-head";
    const st = document.createElement("div");
    st.className = "audit-sub-title";
    st.textContent = "✉️ Обновлённый вариант письма с учётом глубокой проверки";
    const applyBtn = document.createElement("button");
    applyBtn.type = "button";
    applyBtn.className = "btn-primary btn-sm";
    applyBtn.textContent = "Подставить в черновик письма";
    applyBtn.addEventListener("click", () => applyAuditLetter(vac, auditLetter, applyBtn, savedAudit && savedAudit.llm_model));
    oHead.appendChild(st);
    oHead.appendChild(applyBtn);
    const lPreview = document.createElement("div");
    lPreview.className = "audit-letter";
    lPreview.textContent = auditLetter;
    offer.appendChild(oHead);
    offer.appendChild(lPreview);
    sec.appendChild(offer);
  }

  return sec;
}

function buildVacancyMarkdownForAi(vac, savedAudit, liveLetter) {
  const lines = [];
  const title = String(vac.title || "Без названия").trim();
  lines.push(`# ${title}`);

  const meta = [];
  const company = String(vac.company || "").trim();
  if (company && company !== "Не указана") meta.push(`- **Компания:** ${company}`);
  const score = vac.score !== undefined && vac.score !== null ? Number(vac.score) : null;
  if (score !== null && !Number.isNaN(score)) meta.push(`- **Балл:** ${score}/100`);
  if (vac.source) meta.push(`- **Площадка:** ${String(vac.source).trim()}`);
  const location = String(vac.location || "").trim();
  if (location && location !== "Не указан") meta.push(`- **Формат работы / локация:** ${location}`);
  const salary = String(vac.salary || "").trim();
  if (salary && salary !== "Не указана") meta.push(`- **Зарплата:** ${salary}`);
  const fresh = formatRelativeFreshness(vac);
  if (fresh && fresh.text) {
    const freshDetail = fresh.title && fresh.title !== fresh.text ? ` (${fresh.title})` : "";
    meta.push(`- **Свежесть:** ${fresh.text}${freshDetail}`);
  }
  const url = String(vac.url || "").trim();
  if (url) meta.push(`- **Ссылка:** ${url}`);
  const contacts = String(vac.contacts || "").trim();
  if (contacts) meta.push(`- **Контакты:** ${contacts}`);
  if (Boolean(vac.has_test)) {
    meta.push("- **Анкета при отклике:** Да (требуется заполнить форму на площадке)");
  }
  if (meta.length) {
    lines.push("", meta.join("\n"));
  }

  // Чек-лист отклика (пропускаем, если пуст)
  const rawChecklist = Array.isArray(vac.apply_checklist) && vac.apply_checklist.length
    ? vac.apply_checklist
    : ((savedAudit && Array.isArray(savedAudit.application_requirements)) ? savedAudit.application_requirements : []);
  const applyReqs = rawChecklist.map((x) => String(x || "").trim()).filter(Boolean);
  const hasChecklist = Boolean(vac.has_apply_checklist) && applyReqs.length > 0;
  if (hasChecklist) {
    lines.push("", "## Чек-лист отклика");
    for (const item of applyReqs) {
      lines.push(`- ${item}`);
    }
  }

  // Аудит / Предпроверка (собираем только непустые поля)
  const auditParts = [];
  const auditVerdict = (savedAudit && savedAudit.verdict) || vac.audit_verdict || "";
  const vDisplay = getVerdictDisplay(auditVerdict, savedAudit && savedAudit.verdict_label);
  if (vDisplay) {
    auditParts.push(`- **Вердикт:** ${vDisplay.text.replace(/^[^\s]+\s*/, "").trim() || vDisplay.text}`);
  }
  const tldr = savedAudit && savedAudit.tldr ? String(savedAudit.tldr).trim() : "";
  if (tldr) auditParts.push(`- **Коротко:** ${tldr}`);

  const empInfo = (savedAudit && savedAudit.employer_info && typeof savedAudit.employer_info === "object")
    ? savedAudit.employer_info
    : null;
  if (empInfo) {
    const empFacts = [];
    if (empInfo.trusted === true) empFacts.push("проверенный работодатель");
    else if (empInfo.trusted === false) empFacts.push("без галочки верификации");
    if (empInfo.accredited_it === true) empFacts.push("ИТ-аккредитация");
    if (typeof empInfo.open_vacancies === "number") empFacts.push(`открытых вакансий: ${empInfo.open_vacancies}`);
    if (empInfo.area) empFacts.push(`локация: ${empInfo.area}`);
    if (Array.isArray(empInfo.industries) && empInfo.industries.length) {
      empFacts.push(`сфера: ${empInfo.industries.slice(0, 3).join(", ")}`);
    }
    if (empInfo.site_url) empFacts.push(`сайт: ${empInfo.site_url}`);
    if (empFacts.length) auditParts.push(`- **Карточка компании:** ${empFacts.join("; ")}`);
  }

  const empSummary = savedAudit && savedAudit.employer_summary ? String(savedAudit.employer_summary).trim() : "";
  if (empSummary) auditParts.push(`- **О работодателе:** ${empSummary}`);

  const realityCheck = savedAudit && savedAudit.reality_check ? String(savedAudit.reality_check).trim() : "";
  if (realityCheck) auditParts.push(`- **Суть роли и условия:** ${realityCheck}`);

  const breakdown = (savedAudit && savedAudit.score_breakdown && typeof savedAudit.score_breakdown === "object")
    ? savedAudit.score_breakdown
    : null;
  if (breakdown) {
    const bdItems = [];
    if (breakdown.stack_tasks !== undefined && breakdown.stack_tasks !== null) bdItems.push(`стек и задачи ${breakdown.stack_tasks}/25`);
    if (breakdown.experience_level !== undefined && breakdown.experience_level !== null) bdItems.push(`опыт ${breakdown.experience_level}/25`);
    if (breakdown.conditions_fit !== undefined && breakdown.conditions_fit !== null) bdItems.push(`условия ${breakdown.conditions_fit}/25`);
    if (breakdown.company_clarity !== undefined && breakdown.company_clarity !== null) bdItems.push(`ясность компании ${breakdown.company_clarity}/25`);
    if (bdItems.length) auditParts.push(`- **Разбор балла:** ${bdItems.join(", ")}`);
  }

  const positives = [];
  if (savedAudit && Array.isArray(savedAudit.employer_positives)) {
    for (const p of savedAudit.employer_positives) {
      const s = String(p || "").trim();
      if (s) positives.push(s);
    }
  }
  if (!positives.length && vac.pros && String(vac.pros).trim() !== "—") {
    const s = String(vac.pros).trim();
    if (s) positives.push(s);
  }
  if (positives.length) {
    auditParts.push("", "### Плюсы");
    for (const p of positives) auditParts.push(`- ${p}`);
  }

  const risks = [];
  if (savedAudit && Array.isArray(savedAudit.red_flags)) {
    for (const rf of savedAudit.red_flags) {
      const s = String(rf || "").trim();
      if (s) risks.push(s);
    }
  }
  if (!risks.length && vac.red_flags) {
    const s = String(vac.red_flags).trim();
    if (s) risks.push(s);
  }
  if (vac.cons && String(vac.cons).trim() !== "—") {
    const cStr = String(vac.cons).trim();
    if (cStr && !risks.some((r) => r.toLowerCase() === cStr.toLowerCase())) {
      risks.push(cStr);
    }
  }
  if (risks.length) {
    auditParts.push("", "### Риски и флаги");
    for (const r of risks) auditParts.push(`- ${r}`);
  }

  const mustGaps = (savedAudit && Array.isArray(savedAudit.must_have_gaps))
    ? savedAudit.must_have_gaps.map((x) => String(x || "").trim()).filter(Boolean)
    : [];
  const niceGaps = (savedAudit && Array.isArray(savedAudit.nice_to_have_gaps))
    ? savedAudit.nice_to_have_gaps.map((x) => String(x || "").trim()).filter(Boolean)
    : [];
  if (mustGaps.length || niceGaps.length) {
    auditParts.push("", "### Пробелы по требованиям");
    if (mustGaps.length) auditParts.push(`- **Обязательные:** ${mustGaps.join(", ")}`);
    if (niceGaps.length) auditParts.push(`- **Будет плюсом:** ${niceGaps.join(", ")}`);
  }

  const honestFit = (savedAudit && Array.isArray(savedAudit.honest_fit))
    ? savedAudit.honest_fit.map((x) => String(x || "").trim()).filter(Boolean)
    : [];
  if (honestFit.length) {
    auditParts.push("", "### Честная сверка с профилем");
    for (const item of honestFit) auditParts.push(`- ${item}`);
  }

  const hrQuestions = (savedAudit && Array.isArray(savedAudit.questions_for_hr))
    ? savedAudit.questions_for_hr.map((x) => String(x || "").trim()).filter(Boolean)
    : [];
  if (hrQuestions.length) {
    auditParts.push("", "### Вопросы для HR");
    hrQuestions.forEach((q, idx) => auditParts.push(`${idx + 1}. ${q}`));
  }

  if (auditParts.length) {
    lines.push("", "## Аудит / Предпроверка", ...auditParts);
  }

  // Актуальный черновик письма прямо из textarea
  const cleanLetter = String(liveLetter || "").trim();
  if (cleanLetter) {
    const rawClModel = String(vac.cover_letter_model || (savedAudit && savedAudit.llm_model) || "").trim();
    const modelNote = rawClModel ? `\n*Модель: ${rawClModel}*\n` : "\n";
    lines.push("", `## Текущий черновик письма${modelNote}`, cleanLetter);
  }

  // Полный текст описания вакансии
  const fullDesc = String(vac.description || "").trim();
  if (fullDesc) {
    lines.push("", "## Полный текст описания вакансии", "", fullDesc);
  }

  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

function getSimpleMatchDisplay(score) {
  const s = Math.max(0, Math.min(100, Math.round(Number(score || 0))));
  if (s >= 82) return { cls: "match-great", text: `🟢 Отлично подходит · ${s}%` };
  if (s >= 70) return { cls: "match-good", text: `🟡 Хороший вариант · ${s}%` };
  if (s >= 55) return { cls: "match-nuance", text: `🟠 Есть нюансы · ${s}%` };
  return { cls: "match-weak", text: `🔴 Слабое совпадение · ${s}%` };
}

function buildSimpleFitHighlights(vac, savedAudit) {
  const pros = [];
  const pushUnique = (arr, text, maxCount = 2) => {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    if (!clean || clean === "—" || arr.length >= maxCount) return;
    if (arr.some((x) => x.toLower() === clean.toLowerCase())) return;
    arr.push(clean.length > 135 ? `${clean.slice(0, 132).trim()}...` : clean);
  };
  const safePush = (arr, text, maxCount = 2) => {
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    if (!clean || clean === "—" || arr.length >= maxCount) return;
    if (arr.some((x) => x.toLowerCase() === clean.toLowerCase())) return;
    arr.push(clean.length > 135 ? `${clean.slice(0, 132).trim()}...` : clean);
  };

  if (savedAudit && Array.isArray(savedAudit.employer_positives)) {
    for (const p of savedAudit.employer_positives) safePush(pros, p, 2);
  }
  if (pros.length < 2 && vac.pros && vac.pros !== "—") {
    for (const part of String(vac.pros).split(/[;•\n]+/)) safePush(pros, part, 2);
  }
  if (pros.length < 1 && savedAudit && savedAudit.tldr) {
    safePush(pros, savedAudit.tldr, 1);
  }
  if (pros.length < 1 && vac.summary) {
    safePush(pros, vac.summary, 1);
  }

  const watch = [];
  if (savedAudit && Array.isArray(savedAudit.red_flags)) {
    for (const rf of savedAudit.red_flags) safePush(watch, rf, 2);
  }
  if (watch.length < 2 && savedAudit && Array.isArray(savedAudit.must_have_gaps) && savedAudit.must_have_gaps.length) {
    safePush(watch, `Подтянуть или уточнить: ${savedAudit.must_have_gaps.slice(0, 3).join(", ")}`, 2);
  }
  if (watch.length < 2 && vac.red_flags) {
    for (const part of String(vac.red_flags).split(/[;•\n]+/)) safePush(watch, part, 2);
  }
  if (watch.length < 2 && vac.cons && vac.cons !== "—") {
    for (const part of String(vac.cons).split(/[;•\n]+/)) safePush(watch, part, 2);
  }
  void pushUnique;
  return { pros, watch };
}

function daysSinceApplied(vac) {
  if (!vac || (vac.user_status || "") !== "applied") return 0;
  const raw = String(vac.applied_at || vac.updated_at || "").trim();
  const dt = parseVacDate(raw);
  if (!dt) return 0;
  const diffDays = Math.floor((Date.now() - dt.getTime()) / (24 * 60 * 60 * 1000));
  return Math.max(0, diffDays);
}

async function requestFollowupForVacancy(vac, hostNode, triggerBtn = null) {
  if (!hostNode) return;
  const prevBtnTxt = triggerBtn ? triggerBtn.textContent : "";
  if (triggerBtn) {
    triggerBtn.disabled = true;
    triggerBtn.textContent = "⏳ Пишу напоминание...";
  }
  hostNode.classList.remove("hidden");
  hostNode.textContent = "";
  const loadingBox = document.createElement("div");
  loadingBox.className = "followup-box";
  loadingBox.textContent = "⏳ Генерирую короткое вежливое напоминание HR (2-3 предложения)...";
  hostNode.appendChild(loadingBox);

  try {
    const res = await postJson("/api/vacancies/generate-followup", {
      id: vac.id ?? null,
      url: vac.url || "",
      vacancy: vac,
    });
    const text = String(res.followup_text || "").trim();
    if (!text) throw new Error("Пустой текст напоминания.");
    vac._lastFollowupText = text;
    renderFollowupBoxContent(vac, hostNode, text);
    toast("⏰ Напоминание HR готово!");
    await pollLogs();
  } catch (e) {
    hostNode.textContent = "";
    const errBox = document.createElement("div");
    errBox.className = "followup-box";
    errBox.textContent = `Ошибка генерации напоминания: ${e.message}`;
    hostNode.appendChild(errBox);
    toast("Ошибка генерации напоминания HR: " + e.message);
  } finally {
    if (triggerBtn) {
      triggerBtn.disabled = false;
      triggerBtn.textContent = prevBtnTxt || "⏰ Написать напоминание HR";
    }
  }
}

function renderFollowupBoxContent(vac, hostNode, text) {
  hostNode.textContent = "";
  hostNode.classList.remove("hidden");
  const box = document.createElement("div");
  box.className = "followup-box";

  const head = document.createElement("div");
  head.className = "followup-box-head";
  const title = document.createElement("div");
  title.className = "followup-box-title";
  title.textContent = "⏰ Вежливое напоминание HR (можно поправить и скопировать)";
  head.appendChild(title);

  const actions = document.createElement("div");
  actions.className = "btn-group";

  const ta = document.createElement("textarea");
  ta.className = "followup-textarea";
  ta.value = text;

  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "btn-primary btn-sm";
  copyBtn.textContent = "📋 Скопировать";
  copyBtn.addEventListener("click", async () => {
    const ok = await copyToClipboard(ta.value.trim());
    toast(ok ? "Напоминание скопировано в буфер обмена!" : "Не удалось скопировать.");
  });

  const regenBtn = document.createElement("button");
  regenBtn.type = "button";
  regenBtn.className = "btn-secondary btn-sm";
  regenBtn.textContent = "🔄 Другой вариант";
  regenBtn.addEventListener("click", () => requestFollowupForVacancy(vac, hostNode, regenBtn));

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "btn-ghost btn-sm";
  closeBtn.textContent = "✕";
  closeBtn.addEventListener("click", () => hostNode.classList.add("hidden"));

  actions.appendChild(copyBtn);
  actions.appendChild(regenBtn);
  actions.appendChild(closeBtn);
  head.appendChild(actions);

  box.appendChild(head);
  box.appendChild(ta);
  hostNode.appendChild(box);
}

function renderFriendlyEmptyDetailState(pane) {
  pane.textContent = "";
  const wrap = document.createElement("div");
  wrap.className = "empty-all-done-card";

  const searchVal = (
    ($("simpleVacSearchInput") && $("simpleVacSearchInput").value.trim())
    || ($("vacSearchInput") && $("vacSearchInput").value.trim())
    || ""
  );
  const isAllNewDone = (vacStatusFilter === "new" || (uiMode === "simple" && vacStatusFilter === "all")) && !searchVal && vacAuditFilter !== "flagged";

  const icon = document.createElement("div");
  icon.className = "empty-all-done-icon";
  icon.textContent = isAllNewDone ? "✨" : "📭";
  wrap.appendChild(icon);

  const h3 = document.createElement("h3");
  h3.className = "empty-all-done-title";
  if (isAllNewDone) {
    h3.textContent = "🎉 Все новые вакансии разобраны!";
  } else if (searchVal) {
    h3.textContent = "По этому запросу ничего не нашлось";
  } else if (vacStatusFilter === "applied") {
    h3.textContent = "Пока нет отмеченных откликов";
  } else if (vacStatusFilter === "in_progress") {
    h3.textContent = "Диалогов и офферов пока нет";
  } else if (vacStatusFilter === "archive") {
    h3.textContent = "Архив пока пуст";
  } else {
    h3.textContent = "Нет вакансий по выбранным фильтрам";
  }
  wrap.appendChild(h3);

  const sub = document.createElement("p");
  sub.className = "empty-all-done-sub";
  if (isAllNewDone) {
    sub.textContent = "Отличная работа! Все свежие подходящие вакансии уже просмотрены. Можно проверить новые поступления или перейти к своим откликам.";
  } else if (searchVal) {
    sub.textContent = `По запросу «${searchVal}» совпадений нет — попробуйте очистить поиск или расширить фильтры.`;
  } else {
    sub.textContent = "Переключитесь на вкладку «✨ Новые», чтобы разобрать свежие предложения, или запустите новый поиск.";
  }
  wrap.appendChild(sub);

  if (isAllNewDone && vacSchedulerInfoCache && vacSchedulerInfoCache.configured && vacSchedulerInfoCache.next_run) {
    const sched = document.createElement("div");
    sched.className = "empty-all-done-sched";
    sched.textContent = `🕒 Следующая автопроверка: ${vacSchedulerInfoCache.next_run}`;
    wrap.appendChild(sched);
  }

  const acts = document.createElement("div");
  acts.className = "empty-all-done-actions";

  const checkBtn = document.createElement("button");
  checkBtn.type = "button";
  checkBtn.className = "btn-primary";
  checkBtn.textContent = "🔄 Проверить сейчас";
  checkBtn.addEventListener("click", () => triggerQuickCheckNow());
  acts.appendChild(checkBtn);

  if (searchVal || vacAuditFilter === "flagged") {
    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.className = "btn-secondary";
    resetBtn.textContent = "Сбросить фильтры";
    resetBtn.addEventListener("click", () => resetSimpleFilters());
    acts.appendChild(resetBtn);
  } else if (isAllNewDone && vacFunnelSummaryCache.applied > 0) {
    const goAppBtn = document.createElement("button");
    goAppBtn.type = "button";
    goAppBtn.className = "btn-secondary";
    goAppBtn.textContent = `✅ Мои отклики (${vacFunnelSummaryCache.applied})`;
    goAppBtn.addEventListener("click", () => jumpToFunnelTab("applied"));
    acts.appendChild(goAppBtn);
  } else if (!isAllNewDone) {
    const goNewBtn = document.createElement("button");
    goNewBtn.type = "button";
    goNewBtn.className = "btn-secondary";
    goNewBtn.textContent = "✨ Открыть «Новые»";
    goNewBtn.addEventListener("click", () => jumpToFunnelTab("new"));
    acts.appendChild(goNewBtn);
  }

  wrap.appendChild(acts);
  pane.appendChild(wrap);
}

function renderVacancyCard(vac) {
  const pane = $("vacancyDetailPane");
  if (!pane) return;
  pane.textContent = "";

  if (!vac) {
    renderFriendlyEmptyDetailState(pane);
    return;
  }

  const isSimple = uiMode === "simple";
  const savedAudit = parseDeepAudit(vac.deep_audit_json);
  const auditVerdict = (savedAudit && savedAudit.verdict) || vac.audit_verdict || "";
  const curStatus = vac.user_status || "new";
  const score = Number(vac.score || 0);
  const scoreCls = score >= 80 ? "score-high" : (score >= 60 ? "score-mid" : "score-low");
  const scoreBreakdown = (savedAudit && savedAudit.score_breakdown && typeof savedAudit.score_breakdown === "object")
    ? savedAudit.score_breakdown
    : null;

  const rawChecklist = Array.isArray(vac.apply_checklist) && vac.apply_checklist.length
    ? vac.apply_checklist
    : ((savedAudit && Array.isArray(savedAudit.application_requirements)) ? savedAudit.application_requirements : []);
  const applyReqs = rawChecklist.map((x) => String(x || "").trim()).filter(Boolean);
  const hasChecklist = Boolean(vac.has_apply_checklist) || applyReqs.length > 0;

  const mustGaps = (savedAudit && Array.isArray(savedAudit.must_have_gaps))
    ? savedAudit.must_have_gaps.filter((x) => String(x || "").trim())
    : [];
  const niceGaps = (savedAudit && Array.isArray(savedAudit.nice_to_have_gaps))
    ? savedAudit.nice_to_have_gaps.filter((x) => String(x || "").trim())
    : [];

  const initialLetter = getEffectiveCoverLetter(vac, savedAudit);
  vac._lastSavedLetter = vac.cover_letter !== undefined ? String(vac.cover_letter || "") : initialLetter;

  // Ссылки на элементы редактора письма для кнопки отклика
  let letterEditorRef = null;
  let letterStatusRef = null;
  const getLiveLetterText = () => (letterEditorRef ? letterEditorRef.value : initialLetter);

  // Хост-блок для генерации напоминания HR
  const followupHost = document.createElement("div");
  followupHost.className = "hidden";
  if (vac._lastFollowupText) {
    renderFollowupBoxContent(vac, followupHost, vac._lastFollowupText);
  }

  /* 1. ЗАКРЕПЛЁННАЯ ШАПКА ПРАВОЙ КОЛОНКИ */
  const stickyHead = document.createElement("div");
  stickyHead.className = "detail-sticky-head";

  const titleBar = document.createElement("div");
  titleBar.className = "detail-title-bar";

  if (!isSimple) {
    const scoreBadge = document.createElement("div");
    scoreBadge.className = `score-badge-lg ${scoreCls}`;
    scoreBadge.textContent = String(score);
    scoreBadge.title = formatBreakdownTooltip(score, scoreBreakdown);
    titleBar.appendChild(scoreBadge);
  }

  const titleMain = document.createElement("div");
  titleMain.className = "detail-title-main";

  const titleLine = document.createElement("div");
  titleLine.className = "detail-title-line";

  const h2 = document.createElement("h2");
  h2.className = "detail-title-text";
  h2.textContent = vac.title || "Без названия";
  titleLine.appendChild(h2);

  if (isSimple) {
    const sm = getSimpleMatchDisplay(score);
    const matchBadge = document.createElement("span");
    matchBadge.className = `simple-match-badge ${sm.cls}`;
    matchBadge.textContent = sm.text;
    titleLine.appendChild(matchBadge);
  }

  if (vac.url && /^https?:\/\//i.test(vac.url)) {
    const origLink = document.createElement("a");
    origLink.className = "detail-orig-link";
    origLink.href = vac.url;
    origLink.target = "_blank";
    origLink.rel = "noopener noreferrer";
    origLink.textContent = "Оригинал ↗";
    titleLine.appendChild(origLink);
  }

  const vDisplay = getVerdictDisplay(auditVerdict, savedAudit && savedAudit.verdict_label);
  if (vDisplay && (!isSimple || auditVerdict !== "clean")) {
    const vBadge = document.createElement("span");
    vBadge.className = `verdict-badge verdict-${vDisplay.key}`;
    vBadge.textContent = vDisplay.text;
    titleLine.appendChild(vBadge);
  }

  if (Boolean(vac.has_test)) {
    const testBadge = document.createElement("span");
    testBadge.className = "has-test-badge";
    testBadge.textContent = isSimple ? "📝 Есть анкета" : "📝 Анкета при отклике";
    testBadge.title = "Площадка требует заполнить анкету/тест работодателя при отклике; авто-генерация письма пропущена.";
    titleLine.appendChild(testBadge);
  }

  if (vacProfileFilterMode === "__all__" && vac.profile_id) {
    const pBadge = document.createElement("span");
    pBadge.className = "profile-tag-badge";
    pBadge.textContent = profileNamesMap[vac.profile_id] || vac.profile_id;
    titleLine.appendChild(pBadge);
  }

  titleMain.appendChild(titleLine);

  const metaRow = document.createElement("div");
  metaRow.className = "detail-meta-row";

  const compSpan = document.createElement("span");
  compSpan.className = "detail-meta-company";
  compSpan.textContent = vac.company || "Компания не указана";
  metaRow.appendChild(compSpan);

  if (vac.salary && vac.salary !== "Не указана") {
    const salSpan = document.createElement("span");
    salSpan.className = "detail-meta-salary tabular-nums";
    salSpan.textContent = vac.salary;
    metaRow.appendChild(salSpan);
  }

  if (vac.location && vac.location !== "Не указан") {
    const locSpan = document.createElement("span");
    locSpan.textContent = vac.location;
    metaRow.appendChild(locSpan);
  }

  if (vac.source && !isSimple) {
    const srcSpan = document.createElement("span");
    srcSpan.textContent = `Площадка: ${vac.source}`;
    metaRow.appendChild(srcSpan);
  }

  const fresh = formatRelativeFreshness(vac);
  if (fresh) {
    const frSpan = document.createElement("span");
    frSpan.textContent = fresh.text;
    frSpan.title = fresh.title;
    metaRow.appendChild(frSpan);
  }

  if (vac.contacts) {
    const cntSpan = document.createElement("span");
    cntSpan.appendChild(document.createTextNode("Контакты: "));
    cntSpan.appendChild(renderContactsNode(vac.contacts));
    metaRow.appendChild(cntSpan);
  }

  titleMain.appendChild(metaRow);
  titleBar.appendChild(titleMain);
  stickyHead.appendChild(titleBar);

  // Полоса подтверждения после 1-клик отклика
  const confirmBox = document.createElement("div");
  confirmBox.className = "fast-apply-confirm hidden";
  const confirmMsg = document.createElement("span");
  confirmMsg.textContent = Boolean(vac.has_test)
    ? "Анкета вакансии открыта — отметить статус «Откликнулся»?"
    : "Письмо скопировано, вакансия открыта — отметить статус «Откликнулся»?";
  const confirmBtns = document.createElement("div");
  confirmBtns.className = "btn-group";
  const markAppliedBtn = document.createElement("button");
  markAppliedBtn.type = "button";
  markAppliedBtn.className = "btn-success btn-sm";
  markAppliedBtn.textContent = "✅ Отметить «Откликнулся»";
  markAppliedBtn.addEventListener("click", () => {
    confirmBox.classList.add("hidden");
    sendVacancyFeedback(vac, "applied");
  });
  const hideConfirmBtn = document.createElement("button");
  hideConfirmBtn.type = "button";
  hideConfirmBtn.className = "btn-ghost btn-sm";
  hideConfirmBtn.textContent = "Скрыть";
  hideConfirmBtn.addEventListener("click", () => confirmBox.classList.add("hidden"));
  confirmBtns.appendChild(markAppliedBtn);
  confirmBtns.appendChild(hideConfirmBtn);
  confirmBox.appendChild(confirmMsg);
  confirmBox.appendChild(confirmBtns);

  // Полоса выбора причины для «Не подходит» / «Мимо» (тихо обучает движок v10)
  const irrelBar = document.createElement("div");
  irrelBar.className = "irrel-inline-bar hidden";

  const irrelTopRow = document.createElement("div");
  irrelTopRow.className = "irrel-chips-row";
  const irrelLbl = document.createElement("span");
  irrelLbl.style.fontSize = "12px";
  irrelLbl.style.color = "var(--danger-text)";
  irrelLbl.textContent = isSimple ? "Почему не подходит?" : "Причина «Мимо»:";
  irrelTopRow.appendChild(irrelLbl);

  const irrelLearnRow = document.createElement("div");
  irrelLearnRow.className = "irrel-learn-row" + (isSimple ? " hidden" : "");
  const irrelLearnInput = document.createElement("input");
  irrelLearnInput.type = "text";
  irrelLearnInput.className = "irrel-learn-input";
  irrelLearnInput.placeholder = "Чему научить радар? (необязательно, например: не давать 80+ чистому аналитику без сборки)";
  const irrelLearnScope = document.createElement("select");
  irrelLearnScope.className = "learning-rule-scope-sel";
  for (const [k, lbl] of Object.entries(LEARNING_SCOPE_LABELS)) {
    const opt = document.createElement("option");
    opt.value = k;
    opt.textContent = lbl;
    irrelLearnScope.appendChild(opt);
  }
  const irrelLearnChkLbl = document.createElement("label");
  irrelLearnChkLbl.className = "chk irrel-learn-chk";
  const irrelLearnChk = document.createElement("input");
  irrelLearnChk.type = "checkbox";
  irrelLearnChk.checked = true;
  irrelLearnChkLbl.appendChild(irrelLearnChk);
  irrelLearnChkLbl.appendChild(document.createTextNode("Сохранить как правило для AI"));

  irrelLearnRow.appendChild(irrelLearnInput);
  irrelLearnRow.appendChild(irrelLearnScope);
  irrelLearnRow.appendChild(irrelLearnChkLbl);

  const getIrrelLearnOpts = () => {
    const txt = irrelLearnInput.value.trim();
    if (!txt || !irrelLearnChk.checked) return null;
    return { ruleText: txt, saveRule: true, scope: irrelLearnScope.value || "all" };
  };

  for (const preset of IRRELEVANT_PRESETS) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "irrel-chip";
    chip.textContent = preset;
    chip.addEventListener("click", () => {
      irrelBar.classList.add("hidden");
      sendVacancyFeedback(vac, "irrelevant", preset, getIrrelLearnOpts());
    });
    irrelTopRow.appendChild(chip);
  }
  const instantIrrelBtn = document.createElement("button");
  instantIrrelBtn.type = "button";
  instantIrrelBtn.className = "btn-danger-ghost btn-sm";
  instantIrrelBtn.textContent = "Без причины";
  instantIrrelBtn.addEventListener("click", () => {
    irrelBar.classList.add("hidden");
    sendVacancyFeedback(vac, "irrelevant", "Не подходит", getIrrelLearnOpts());
  });
  irrelTopRow.appendChild(instantIrrelBtn);

  if (!isSimple) {
    const blacklistCompBtn = document.createElement("button");
    blacklistCompBtn.type = "button";
    blacklistCompBtn.id = "blacklistCompanyBtn";
    blacklistCompBtn.className = "btn-danger-ghost btn-sm btn-blacklist-company";
    blacklistCompBtn.textContent = "⛔ Компанию в ЧС";
    blacklistCompBtn.title = `Добавить «${vac.company || "компанию"}» в чёрный список профиля и перевести все её новые вакансии в skipped`;
    blacklistCompBtn.addEventListener("click", () => {
      irrelBar.classList.add("hidden");
      blacklistVacancyCompany(vac, blacklistCompBtn);
    });
    irrelTopRow.appendChild(blacklistCompBtn);
  }

  irrelLearnInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      irrelBar.classList.add("hidden");
      sendVacancyFeedback(vac, "irrelevant", "Другое", getIrrelLearnOpts());
    }
  });

  irrelBar.appendChild(irrelTopRow);
  irrelBar.appendChild(irrelLearnRow);

  // Панель «✏️ Поправить бота» с 2 режимами: «🎓 Разбор от AI» (по умолчанию) и «⚡ Быстрое правило»
  const quickLearnBar = document.createElement("div");
  quickLearnBar.className = "quick-learn-bar quick-learn-panel hidden";

  const qlTop = document.createElement("div");
  qlTop.className = "quick-learn-head";

  const qlTabs = document.createElement("div");
  qlTabs.className = "learn-mode-tabs";

  const tabCritBtn = document.createElement("button");
  tabCritBtn.type = "button";
  tabCritBtn.className = "learn-mode-tab active";
  tabCritBtn.textContent = "🎓 Разбор от AI";

  const tabQuickBtn = document.createElement("button");
  tabQuickBtn.type = "button";
  tabQuickBtn.className = "learn-mode-tab";
  tabQuickBtn.textContent = "⚡ Быстрое правило";

  qlTabs.appendChild(tabCritBtn);
  qlTabs.appendChild(tabQuickBtn);

  const qlCloseBtn = document.createElement("button");
  qlCloseBtn.type = "button";
  qlCloseBtn.className = "btn-ghost btn-sm";
  qlCloseBtn.textContent = "✕";
  qlCloseBtn.addEventListener("click", () => quickLearnBar.classList.add("hidden"));

  qlTop.appendChild(qlTabs);
  qlTop.appendChild(qlCloseBtn);
  quickLearnBar.appendChild(qlTop);

  const qlCritiqueBox = document.createElement("div");
  qlCritiqueBox.className = "critique-box";
  const qlCritTa = document.createElement("textarea");
  qlCritTa.rows = 3;
  qlCritTa.className = "critique-textarea";
  qlCritTa.placeholder = "Вставь сюда разбор ошибок оценки, рисков или письма из внешнего чата с AI — радар сам выделит системные правила по контурам и объединит без дублей...";
  const qlCritRow = document.createElement("div");
  qlCritRow.className = "critique-actions-row";
  const qlCritBtn = document.createElement("button");
  qlCritBtn.type = "button";
  qlCritBtn.className = "btn-primary btn-sm";
  qlCritBtn.textContent = "🧠 Разобрать и усвоить";
  const qlCritRes = document.createElement("span");
  qlCritRes.className = "critique-result-inline hidden";
  qlCritBtn.addEventListener("click", async () => {
    const ok = await ingestCritiqueRequest(qlCritTa.value, vac, qlCritBtn, qlCritRes);
    if (ok) qlCritTa.value = "";
  });
  qlCritRow.appendChild(qlCritBtn);
  qlCritRow.appendChild(qlCritRes);
  qlCritiqueBox.appendChild(qlCritTa);
  qlCritiqueBox.appendChild(qlCritRow);
  quickLearnBar.appendChild(qlCritiqueBox);

  const qlQuickRow = document.createElement("div");
  qlQuickRow.className = "irrel-learn-row hidden";
  const qlScope = document.createElement("select");
  qlScope.className = "learning-rule-scope-sel";
  for (const [k, lbl] of Object.entries(LEARNING_SCOPE_LABELS)) {
    const opt = document.createElement("option");
    opt.value = k;
    opt.textContent = lbl;
    qlScope.appendChild(opt);
  }
  const qlInput = document.createElement("input");
  qlInput.type = "text";
  qlInput.className = "irrel-learn-input";
  qlInput.placeholder = "Например: в письмах не упоминать проект X / снижать балл при обязательном свободном английском";
  const qlSaveBtn = document.createElement("button");
  qlSaveBtn.type = "button";
  qlSaveBtn.className = "btn-primary btn-sm";
  qlSaveBtn.textContent = "💾 Сохранить правило";
  const submitQuickRule = async () => {
    const txt = qlInput.value.trim();
    if (!txt) {
      toast("Напиши короткое правило для AI.");
      qlInput.focus();
      return;
    }
    qlSaveBtn.disabled = true;
    const created = await addLearningRule(txt, qlScope.value || "all", vac.id ?? null);
    qlSaveBtn.disabled = false;
    if (created) {
      qlInput.value = "";
      quickLearnBar.classList.add("hidden");
    }
  };
  qlSaveBtn.addEventListener("click", submitQuickRule);
  qlInput.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      submitQuickRule();
    }
  });
  qlQuickRow.appendChild(qlScope);
  qlQuickRow.appendChild(qlInput);
  qlQuickRow.appendChild(qlSaveBtn);
  quickLearnBar.appendChild(qlQuickRow);

  tabCritBtn.addEventListener("click", () => {
    tabCritBtn.classList.add("active");
    tabQuickBtn.classList.remove("active");
    qlCritiqueBox.classList.remove("hidden");
    qlQuickRow.classList.add("hidden");
    qlCritTa.focus();
  });
  tabQuickBtn.addEventListener("click", () => {
    tabQuickBtn.classList.add("active");
    tabCritBtn.classList.remove("active");
    qlQuickRow.classList.remove("hidden");
    qlCritiqueBox.classList.add("hidden");
    qlInput.focus();
  });

  // Предохранитель перед копированием и открытием
  const letterGuardBox = document.createElement("div");
  letterGuardBox.id = "letterGuardConfirmBox";
  letterGuardBox.className = "letter-guard-box hidden";

  // Общий обработчик «Копировать для AI»
  const handleCopyForAi = async (btnEl = null) => {
    const md = buildVacancyMarkdownForAi(vac, savedAudit, getLiveLetterText());
    const ok = await copyToClipboard(md);
    if (ok) {
      toast("Сводка для AI скопирована в буфер обмена!");
      if (btnEl) {
        const prev = btnEl.textContent;
        btnEl.textContent = "✅ Скопировано";
        btnEl.classList.add("is-copied");
        setTimeout(() => {
          if (btnEl.isConnected) {
            btnEl.textContent = prev;
            btnEl.classList.remove("is-copied");
          }
        }, 1800);
      }
    } else {
      toast("Не удалось скопировать сводку в буфер обмена.");
    }
  };

  if (isSimple) {
    /* ПРОСТОЙ РЕЖИМ: 1 главная кнопка + 2 простые кнопки статуса + выпадающее меню «••• Ещё» */
    const sBar = document.createElement("div");
    sBar.className = "simple-action-bar";

    const sLeft = document.createElement("div");
    sLeft.className = "simple-action-left";

    const heroBtn = document.createElement("button");
    heroBtn.type = "button";
    heroBtn.id = "copyAndOpenVacBtn";
    heroBtn.className = "btn-simple-hero";
    heroBtn.textContent = Boolean(vac.has_test) ? "📝 Открыть анкету вакансии" : "🚀 Откликнуться";
    heroBtn.title = Boolean(vac.has_test)
      ? "Открыть вакансию с анкетой работодателя"
      : "Скопировать письмо (с проверкой чек-листа) и открыть вакансию";
    heroBtn.addEventListener("click", () => {
      fastApplyVacancy(vac, getLiveLetterText, confirmBox, letterStatusRef, {
        hasChecklist,
        guardBox: letterGuardBox,
        letterEditor: letterEditorRef,
      });
    });
    sLeft.appendChild(heroBtn);

    const likeBtn = document.createElement("button");
    likeBtn.type = "button";
    likeBtn.className = "btn-simple-like" + (curStatus === "applied" ? " active" : "");
    likeBtn.textContent = "👍 Откликнулся";
    likeBtn.addEventListener("click", () => {
      irrelBar.classList.add("hidden");
      sendVacancyFeedback(vac, "applied");
    });
    sLeft.appendChild(likeBtn);

    const dislikeBtn = document.createElement("button");
    dislikeBtn.type = "button";
    dislikeBtn.className = "btn-simple-dislike" + (curStatus === "irrelevant" ? " active" : "");
    dislikeBtn.textContent = "👎 Не подходит";
    dislikeBtn.addEventListener("click", () => {
      quickLearnBar.classList.add("hidden");
      irrelBar.classList.toggle("hidden");
    });
    sLeft.appendChild(dislikeBtn);

    sBar.appendChild(sLeft);

    // Выпадающее меню «••• Ещё»
    const moreMenu = document.createElement("details");
    moreMenu.className = "simple-more-menu";
    const moreSum = document.createElement("summary");
    moreSum.textContent = "••• Ещё";
    moreMenu.appendChild(moreSum);

    const moreDrop = document.createElement("div");
    moreDrop.className = "simple-more-dropdown";

    const addMoreItem = (label, handler, { active = false, danger = false } = {}) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "simple-more-item" + (active ? " is-active" : "") + (danger ? " is-danger" : "");
      b.textContent = label;
      b.addEventListener("click", () => {
        moreMenu.open = false;
        handler(b);
      });
      moreDrop.appendChild(b);
    };
    const addMoreSep = () => {
      const sep = document.createElement("div");
      sep.className = "dropdown-sep";
      moreDrop.appendChild(sep);
    };

    addMoreItem("💬 Диалог", () => sendVacancyFeedback(vac, "interview"), { active: curStatus === "interview" });
    addMoreItem("🎉 Оффер", () => sendVacancyFeedback(vac, "offer"), { active: curStatus === "offer" });
    addMoreItem("❌ Отказ", () => sendVacancyFeedback(vac, "rejected"), { active: curStatus === "rejected" });
    addMoreItem("⭐ Сохранить", () => sendVacancyFeedback(vac, "saved"), { active: curStatus === "saved" });
    addMoreSep();

    if (initialLetter.trim()) {
      addMoreItem("🔄 Переписать письмо", (b) => generateVacancyLetter(vac, true, b));
    } else {
      addMoreItem("✍️ Написать письмо", (b) => generateVacancyLetter(vac, false, b));
    }
    if (curStatus === "applied") {
      addMoreItem("⏰ Написать напоминание HR", () => requestFollowupForVacancy(vac, followupHost));
    }
    addMoreItem("🔍 Проверить компанию", (b) => runDeepAudit(vac, b));
    addMoreSep();

    addMoreItem("📋 Для AI", () => handleCopyForAi());
    addMoreItem("✏️ Поправить бота", () => {
      irrelBar.classList.add("hidden");
      quickLearnBar.classList.toggle("hidden");
      if (!quickLearnBar.classList.contains("hidden")) {
        if (!qlCritiqueBox.classList.contains("hidden")) qlCritTa.focus();
        else qlInput.focus();
      }
    });
    addMoreItem("⛔ Компанию в ЧС", (b) => blacklistVacancyCompany(vac, b), { danger: true });

    moreMenu.appendChild(moreDrop);
    sBar.appendChild(moreMenu);
    stickyHead.appendChild(sBar);
  } else {
    /* РАСШИРЕННЫЙ РЕЖИМ: 100% открытая панель про-кнопок и статусов */
    const controlsBar = document.createElement("div");
    controlsBar.className = "detail-controls-bar";

    const primaryActions = document.createElement("div");
    primaryActions.className = "detail-primary-actions";

    if (initialLetter.trim()) {
      const fastBtn = document.createElement("button");
      fastBtn.type = "button";
      fastBtn.id = "copyAndOpenVacBtn";
      fastBtn.className = "btn-primary";
      fastBtn.textContent = "⚡ Копировать письмо и открыть ↗";
      fastBtn.title = "Скопировать актуальный (в том числе отредактированный) текст письма и открыть вакансию";
      fastBtn.addEventListener("click", () =>
        fastApplyVacancy(vac, getLiveLetterText, confirmBox, letterStatusRef, {
          hasChecklist,
          guardBox: letterGuardBox,
          letterEditor: letterEditorRef,
        })
      );
      primaryActions.appendChild(fastBtn);

      const regenBtn = document.createElement("button");
      regenBtn.type = "button";
      regenBtn.className = "btn-secondary";
      regenBtn.textContent = "🔄 Перегенерировать";
      regenBtn.title = "Перегенерировать сопроводительное письмо";
      regenBtn.addEventListener("click", () => generateVacancyLetter(vac, true, regenBtn));
      primaryActions.appendChild(regenBtn);
    } else {
      const genBtn = document.createElement("button");
      genBtn.type = "button";
      genBtn.className = "btn-gen-letter";
      genBtn.textContent = "✍️ Сгенерировать письмо";
      genBtn.addEventListener("click", () => generateVacancyLetter(vac, false, genBtn));
      primaryActions.appendChild(genBtn);
    }

    const deepAuditBtn = document.createElement("button");
    deepAuditBtn.type = "button";
    deepAuditBtn.id = "deepAuditActionBtn";
    deepAuditBtn.className = "btn-deep-audit";
    deepAuditBtn.textContent = "🔍 Глубокая проверка работодателя и вакансии";
    deepAuditBtn.title = "Пробить карточку работодателя, надёжность компании, скрытые риски, честную сверку и вопросы для HR";
    deepAuditBtn.addEventListener("click", () => runDeepAudit(vac, deepAuditBtn));
    primaryActions.appendChild(deepAuditBtn);

    if (curStatus === "applied") {
      const fuBtn = document.createElement("button");
      fuBtn.type = "button";
      fuBtn.className = "btn-secondary";
      fuBtn.textContent = "⏰ Написать напоминание HR";
      fuBtn.addEventListener("click", () => requestFollowupForVacancy(vac, followupHost, fuBtn));
      primaryActions.appendChild(fuBtn);
    }

    const copyAiBtn = document.createElement("button");
    copyAiBtn.type = "button";
    copyAiBtn.className = "btn-secondary btn-copy-ai";
    copyAiBtn.textContent = "📋 Для AI";
    copyAiBtn.title = "Скопировать полную сводку вакансии в Markdown (метаданные, чек-лист, аудит, черновик письма и полное описание) для чата с нейросетью";
    copyAiBtn.addEventListener("click", () => handleCopyForAi(copyAiBtn));
    primaryActions.appendChild(copyAiBtn);

    controlsBar.appendChild(primaryActions);

    const statusStrip = document.createElement("div");
    statusStrip.className = "detail-status-strip";
    const statusButtons = [
      { status: "saved", label: "⭐", title: "Интересно", cls: "" },
      { status: "applied", label: "✅ Откликнулся", title: "Откликнулся", cls: "" },
      { status: "interview", label: "💬 Диалог", title: "Диалог / интервью", cls: "" },
      { status: "offer", label: "🎉 Оффер", title: "Оффер", cls: " st-offer" },
      { status: "rejected", label: "❌ Отказ", title: "Отказ", cls: " st-reject" },
    ];
    for (const sb of statusButtons) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "st-btn" + sb.cls + (curStatus === sb.status ? " active" : "");
      b.textContent = sb.label;
      b.title = sb.title;
      b.addEventListener("click", () => {
        irrelBar.classList.add("hidden");
        sendVacancyFeedback(vac, sb.status);
      });
      statusStrip.appendChild(b);
    }

    const irrelBtn = document.createElement("button");
    irrelBtn.type = "button";
    irrelBtn.className = "st-btn st-irrel" + (curStatus === "irrelevant" ? " active" : "");
    irrelBtn.textContent = "🚫 Мимо";
    irrelBtn.title = "Отправить вакансию в «Мимо» и при желании научить радар";
    irrelBtn.addEventListener("click", () => {
      quickLearnBar.classList.add("hidden");
      irrelBar.classList.toggle("hidden");
    });
    statusStrip.appendChild(irrelBtn);

    const teachBotBtn = document.createElement("button");
    teachBotBtn.type = "button";
    teachBotBtn.id = "teachBotActionBtn";
    teachBotBtn.className = "st-btn st-learn";
    teachBotBtn.textContent = "✏️ Поправить бота";
    teachBotBtn.title = "Вставить разбор ошибок от AI-наставника или добавить быстрое правило без перевода в «Мимо»";
    teachBotBtn.addEventListener("click", () => {
      irrelBar.classList.add("hidden");
      quickLearnBar.classList.toggle("hidden");
      if (!quickLearnBar.classList.contains("hidden")) {
        if (!qlCritiqueBox.classList.contains("hidden")) qlCritTa.focus();
        else qlInput.focus();
      }
    });
    statusStrip.appendChild(teachBotBtn);

    controlsBar.appendChild(statusStrip);
    stickyHead.appendChild(controlsBar);
  }

  stickyHead.appendChild(confirmBox);
  stickyHead.appendChild(irrelBar);
  stickyHead.appendChild(quickLearnBar);
  pane.appendChild(stickyHead);

  /* 2. ПРОКРУЧИВАЕМОЕ ТЕЛО ПРАВОЙ КОЛОНКИ */
  const body = document.createElement("div");
  body.className = "detail-scroll-body" + (simpleTriageAnimateNext ? " vac-pane-transition" : "");
  simpleTriageAnimateNext = false;

  // 2.0. Напоминание HR для откликов возрастом >= 4 дней
  const appliedDays = daysSinceApplied(vac);
  if (curStatus === "applied" && appliedDays >= 4) {
    const nudge = document.createElement("div");
    nudge.className = "followup-nudge-bar";
    const msg = document.createElement("span");
    msg.textContent = `⏰ Прошло ${appliedDays} дн. с момента отклика — самое время мягко напомнить о себе HR.`;
    const nBtn = document.createElement("button");
    nBtn.type = "button";
    nBtn.className = "btn-primary btn-sm";
    nBtn.textContent = "⏰ Написать напоминание HR";
    nBtn.addEventListener("click", () => requestFollowupForVacancy(vac, followupHost, nBtn));
    nudge.appendChild(msg);
    nudge.appendChild(nBtn);
    body.appendChild(nudge);
  }
  body.appendChild(followupHost);

  // 2.1. Баннер чек-листа отклика (если есть обязательные вопросы или кодовое слово)
  if (hasChecklist) {
    const clBanner = document.createElement("div");
    clBanner.className = "detail-checklist-banner";
    const clTitle = document.createElement("div");
    clTitle.className = "detail-checklist-title";
    clTitle.textContent = "📋 Чек-лист отклика (проверь перед отправкой):";
    clBanner.appendChild(clTitle);
    if (applyReqs.length) {
      const ul = document.createElement("ul");
      ul.className = "detail-checklist-list";
      for (const req of applyReqs) {
        const li = document.createElement("li");
        li.textContent = req;
        ul.appendChild(li);
      }
      clBanner.appendChild(ul);
    } else {
      const note = document.createElement("div");
      note.textContent = "В тексте вакансии обнаружены специальные условия или вопросы для сопроводительного письма.";
      clBanner.appendChild(note);
    }
    const clVerifyLbl = document.createElement("label");
    clVerifyLbl.className = "chk checklist-verify-chk";
    const clVerifyCb = document.createElement("input");
    clVerifyCb.type = "checkbox";
    clVerifyCb.checked = Boolean(vac._checklistVerified);
    clVerifyCb.addEventListener("change", () => {
      vac._checklistVerified = Boolean(clVerifyCb.checked);
      if (vac._checklistVerified) letterGuardBox.classList.add("hidden");
    });
    clVerifyLbl.appendChild(clVerifyCb);
    clVerifyLbl.appendChild(document.createTextNode("Я проверил(а) пункты чек-листа в письме"));
    clBanner.appendChild(clVerifyLbl);
    body.appendChild(clBanner);
  }

  // 2.2. Простой режим: 2-колоночный мини-блок «Почему подходит / На что обратить внимание»
  // Расширенный режим: привычная выжимка TL;DR + чипы пробелов
  if (isSimple) {
    const { pros, watch } = buildSimpleFitHighlights(vac, savedAudit);
    const fitGrid = document.createElement("div");
    fitGrid.className = "simple-fit-grid";

    const prosCard = document.createElement("div");
    prosCard.className = "simple-fit-card is-pros";
    const pTitle = document.createElement("div");
    pTitle.className = "simple-fit-title";
    pTitle.textContent = "✅ Почему подходит";
    prosCard.appendChild(pTitle);
    if (pros.length) {
      const ul = document.createElement("ul");
      ul.className = "simple-fit-list";
      for (const item of pros) {
        const li = document.createElement("li");
        li.textContent = item;
        ul.appendChild(li);
      }
      prosCard.appendChild(ul);
    } else {
      const m = document.createElement("div");
      m.className = "simple-fit-muted";
      m.textContent = "Совпадает с основным направлением вашего резюме.";
      prosCard.appendChild(m);
    }
    fitGrid.appendChild(prosCard);

    const watchCard = document.createElement("div");
    watchCard.className = "simple-fit-card is-watch" + (watch.length ? "" : " is-clean");
    const wTitle = document.createElement("div");
    wTitle.className = "simple-fit-title";
    wTitle.textContent = "⚠️ На что обратить внимание";
    watchCard.appendChild(wTitle);
    if (watch.length) {
      const ul = document.createElement("ul");
      ul.className = "simple-fit-list";
      for (const item of watch) {
        const li = document.createElement("li");
        li.textContent = item;
        ul.appendChild(li);
      }
      watchCard.appendChild(ul);
    } else {
      const m = document.createElement("div");
      m.className = "simple-fit-muted";
      m.textContent = "Явных подвохов или критичных пробелов не обнаружено.";
      watchCard.appendChild(m);
    }
    fitGrid.appendChild(watchCard);
    body.appendChild(fitGrid);
  } else {
    const tldrText = String((savedAudit && savedAudit.tldr) || vac.summary || "").trim();
    if (tldrText || mustGaps.length || niceGaps.length) {
      const overview = document.createElement("div");
      overview.className = "detail-overview";
      if (tldrText) {
        const tldrEl = document.createElement("div");
        tldrEl.className = "detail-tldr";
        tldrEl.textContent = tldrText;
        overview.appendChild(tldrEl);
      }
      if (mustGaps.length || niceGaps.length) {
        const gapsRow = document.createElement("div");
        gapsRow.className = "vac-gaps-row";
        if (mustGaps.length) {
          const lbl = document.createElement("span");
          lbl.className = "gap-group-label";
          lbl.textContent = "Подтянуть:";
          gapsRow.appendChild(lbl);
          for (const g of mustGaps) {
            const ch = document.createElement("span");
            ch.className = "gap-chip gap-chip-must";
            ch.textContent = String(g);
            gapsRow.appendChild(ch);
          }
        }
        if (niceGaps.length) {
          const lbl = document.createElement("span");
          lbl.className = "gap-group-label";
          lbl.textContent = "Будет плюсом:";
          gapsRow.appendChild(lbl);
          for (const g of niceGaps) {
            const ch = document.createElement("span");
            ch.className = "gap-chip gap-chip-nice";
            ch.textContent = String(g);
            gapsRow.appendChild(ch);
          }
        }
        overview.appendChild(gapsRow);
      }
      body.appendChild(overview);
    }
  }

  // 2.3. Редактируемый блок сопроводительного письма (с автосохранением в БД)
  const letterSec = document.createElement("div");
  letterSec.className = "detail-section";

  const letterHead = document.createElement("div");
  letterHead.className = "detail-sec-head";

  const letterTitle = document.createElement("h3");
  letterTitle.className = "detail-sec-title";
  letterTitle.textContent = "✉️ Сопроводительное письмо";

  const rawClModel = String(vac.cover_letter_model || (savedAudit && savedAudit.llm_model) || "").trim();
  if (!isSimple && rawClModel && initialLetter.trim()) {
    const modelBadge = document.createElement("span");
    modelBadge.className = "letter-model-badge";
    modelBadge.textContent = formatCoverLetterModelBadge(rawClModel);
    modelBadge.title = `Модель генерации письма: ${rawClModel}`;
    letterTitle.appendChild(modelBadge);
  }

  const saveStatus = document.createElement("span");
  saveStatus.id = "letterSaveStatus";
  saveStatus.className = "letter-save-status";
  saveStatus.textContent = initialLetter.trim()
    ? (isSimple ? "Можно поправить прямо здесь" : "Можно редактировать (автосохранение)")
    : "Черновик пока пуст";
  letterTitle.appendChild(saveStatus);
  letterHead.appendChild(letterTitle);

  const letterTools = document.createElement("div");
  letterTools.className = "btn-group";

  const learnLetterBanner = document.createElement("div");
  learnLetterBanner.className = "letter-learned-banner hidden";

  const learnLetterBtn = document.createElement("button");
  learnLetterBtn.type = "button";
  learnLetterBtn.id = "learnFromLetterBtn";
  learnLetterBtn.className = "btn-secondary btn-sm btn-learn-letter";
  learnLetterBtn.textContent = isSimple ? "🎓 Запомнить мой стиль" : "🎓 Обучить на этом письме";
  learnLetterBtn.title = "Сохранить этот текст как эталон стиля и автоматически извлечь системные уроки из отличий от черновика бота";

  const syncLearnLetterBtnState = (curText) => {
    const cleanCur = String(curText || "").replace(/\r\n/g, "\n").trim();
    const cleanOrig = String(vac.original_cover_letter || "").replace(/\r\n/g, "\n").trim();
    const isDiffFromBot = Boolean(cleanCur) && cleanCur !== cleanOrig;
    learnLetterBtn.classList.toggle("is-edited-highlight", isDiffFromBot);
    if (isSimple) {
      learnLetterBtn.classList.toggle("hidden", !isDiffFromBot);
    } else {
      learnLetterBtn.classList.remove("hidden");
    }
  };

  learnLetterBtn.addEventListener("click", async () => {
    const liveVal = getLiveLetterText().trim();
    if (liveVal.length < 20) {
      toast("Сначала вставь или отредактируй сопроводительное письмо (минимум 20 символов).");
      return;
    }
    const prevTxt = learnLetterBtn.textContent;
    learnLetterBtn.disabled = true;
    learnLetterBtn.textContent = "⏳ Запоминаю стиль...";
    try {
      const res = await postJson("/api/vacancies/learn-from-letter", {
        vacancy_id: vac.id ?? null,
        id: vac.id ?? null,
        url: vac.url || "",
        vacancy: vac,
        golden_letter: liveVal,
      });
      if (res.vacancy) Object.assign(vac, res.vacancy);
      if (Array.isArray(res.rules)) renderLearningRulesList(res.rules);
      if (Array.isArray(res.letter_examples)) renderLetterExamplesList(res.letter_examples);
      const addedCnt = Array.isArray(res.rules_added) ? res.rules_added.length : 0;
      const updCnt = Array.isArray(res.rules_updated) ? res.rules_updated.length : 0;
      const ruleNote = (addedCnt || updCnt) ? ` (правил +${addedCnt} / ~${updCnt})` : "";
      const summaryMsg = String(res.learned_summary || "Эталон сохранён для похожих вакансий.").trim();
      learnLetterBanner.textContent = `🎓 Стиль запомнен${ruleNote}. Выучено: ${summaryMsg}`;
      learnLetterBanner.classList.remove("hidden");
      saveStatus.className = "letter-save-status is-saved";
      saveStatus.textContent = "✓ Стиль запомнен";
      toast("🎓 Письмо сохранено как эталон вашего стиля!");
      await pollLogs();
    } catch (e) {
      toast("Ошибка обучения на письме: " + e.message);
    } finally {
      learnLetterBtn.disabled = false;
      learnLetterBtn.textContent = prevTxt;
      syncLearnLetterBtnState(getLiveLetterText());
    }
  });
  letterTools.appendChild(learnLetterBtn);

  const copyLetterBtn = document.createElement("button");
  copyLetterBtn.type = "button";
  copyLetterBtn.className = "btn-secondary btn-sm";
  copyLetterBtn.textContent = isSimple ? "📋 Скопировать" : "📋 Копировать письмо";
  copyLetterBtn.addEventListener("click", async () => {
    const liveVal = getLiveLetterText().trim();
    if (!liveVal) {
      toast("Поле письма пока пустое — сначала сгенерируйте письмо или введите текст.");
      return;
    }
    await persistCoverLetterNow(vac, liveVal, saveStatus);
    const ok = await copyToClipboard(liveVal);
    toast(ok ? "Письмо скопировано в буфер обмена!" : "Не удалось скопировать письмо.");
  });
  letterTools.appendChild(copyLetterBtn);
  letterHead.appendChild(letterTools);
  letterSec.appendChild(letterHead);

  // Предохранитель перед копированием/открытием + баннер активных предупреждений по письму
  letterSec.appendChild(letterGuardBox);

  const letterWarnBanner = document.createElement("div");
  letterWarnBanner.id = "letterWarningsBanner";
  letterWarnBanner.className = "letter-warnings-banner hidden";
  const renderLetterWarningsBanner = (curText) => {
    const { letterWarnings } = collectLetterLiveWarnings(vac, curText, hasChecklist);
    letterWarnBanner.textContent = "";
    if (!letterWarnings.length) {
      letterWarnBanner.classList.add("hidden");
      return;
    }
    const wTitle = document.createElement("div");
    wTitle.className = "letter-warnings-title";
    wTitle.textContent = `⚠️ Требует внимания перед отправкой (${letterWarnings.length}):`;
    letterWarnBanner.appendChild(wTitle);
    const wList = document.createElement("ul");
    wList.className = "letter-warnings-list";
    for (const w of letterWarnings) {
      const li = document.createElement("li");
      li.textContent = w;
      wList.appendChild(li);
    }
    letterWarnBanner.appendChild(wList);
    letterWarnBanner.classList.remove("hidden");
  };
  letterSec.appendChild(letterWarnBanner);

  const hasTestHint = document.createElement("div");
  hasTestHint.id = "hasTestLetterHint";
  hasTestHint.className = "has-test-letter-hint" + (Boolean(vac.has_test) && !initialLetter.trim() ? "" : " hidden");
  hasTestHint.textContent = "📝 При отклике требуется анкета работодателя: авто-генерация письма пропущена (можно сгенерировать вручную).";
  letterSec.appendChild(hasTestHint);

  const editor = document.createElement("textarea");
  editor.id = "detailCoverLetterInput";
  editor.className = "cover-letter-editor";
  editor.placeholder = isSimple
    ? "Здесь появится готовое письмо — можно отредактировать вручную, изменения сохраняются автоматически..."
    : "Нажми «✍️ Сгенерировать письмо» выше или напиши свой текст отклика здесь — любые правки автоматически сохраняются в базу...";
  editor.value = initialLetter;
  letterEditorRef = editor;
  letterStatusRef = saveStatus;
  renderLetterWarningsBanner(initialLetter);
  syncLearnLetterBtnState(initialLetter);

  editor.addEventListener("input", () => {
    autoResizeTextarea(editor);
    renderLetterWarningsBanner(editor.value);
    syncLearnLetterBtnState(editor.value);
    hasTestHint.classList.toggle("hidden", !Boolean(vac.has_test) || Boolean(editor.value.trim()));
    letterGuardBox.classList.add("hidden");
    saveStatus.className = "letter-save-status";
    saveStatus.textContent = "Несохранённые правки...";
    if (letterAutosaveTimer) clearTimeout(letterAutosaveTimer);
    pendingLetterSaveState = {
      vac,
      getText: () => editor.value,
      statusEl: saveStatus,
    };
    letterAutosaveTimer = setTimeout(() => {
      letterAutosaveTimer = null;
      pendingLetterSaveState = null;
      persistCoverLetterNow(vac, editor.value, saveStatus).then(() => renderLetterWarningsBanner(editor.value));
    }, 800);
  });

  editor.addEventListener("blur", () => {
    if (letterAutosaveTimer) {
      clearTimeout(letterAutosaveTimer);
      letterAutosaveTimer = null;
      pendingLetterSaveState = null;
    }
    persistCoverLetterNow(vac, editor.value, saveStatus).then(() => renderLetterWarningsBanner(editor.value));
  });

  letterSec.appendChild(editor);
  letterSec.appendChild(learnLetterBanner);
  body.appendChild(letterSec);
  requestAnimationFrame(() => autoResizeTextarea(editor));

  // 2.4. Блок аудита и глубокой проверки работодателя
  // В Простом режиме — внутри свёрнутого аккордеона (раскрыт после ручной проверки); в Расширенном — открыт полностью!
  if (isSimple) {
    const auditAcc = document.createElement("details");
    auditAcc.className = "detail-accordion";
    if (vac._manualRecheck) auditAcc.open = true;
    const auditSum = document.createElement("summary");
    const aSpan1 = document.createElement("span");
    aSpan1.textContent = "🔍 Подробнее о компании, проверке и вопросах для HR";
    const aSpan2 = document.createElement("span");
    aSpan2.className = "letter-save-status";
    aSpan2.textContent = (savedAudit && savedAudit.manual_recheck) ? "проверено ▾" : "развернуть ▾";
    auditSum.appendChild(aSpan1);
    auditSum.appendChild(aSpan2);
    auditAcc.appendChild(auditSum);

    const auditBody = document.createElement("div");
    auditBody.className = "detail-accordion-body";
    auditBody.appendChild(renderDeepAuditBlock(vac, savedAudit));
    auditAcc.appendChild(auditBody);
    body.appendChild(auditAcc);
  } else {
    body.appendChild(renderDeepAuditBlock(vac, savedAudit));
  }

  // 2.5. Сворачиваемые секции (аккордеоны): Полный текст вакансии + Диалог с HR и заметки
  const descAcc = document.createElement("details");
  descAcc.className = "detail-accordion";
  const descSum = document.createElement("summary");
  const descLen = String(vac.description || "").trim().length;
  descSum.textContent = "";
  const dSpan1 = document.createElement("span");
  dSpan1.textContent = isSimple ? "📄 Полный текст вакансии" : "📄 Полный текст описания вакансии";
  const dSpan2 = document.createElement("span");
  dSpan2.className = "letter-save-status tabular-nums";
  dSpan2.textContent = descLen > 0 ? `${descLen} симв. ▾` : "пусто ▾";
  descSum.appendChild(dSpan1);
  descSum.appendChild(dSpan2);
  descAcc.appendChild(descSum);

  const descBody = document.createElement("div");
  descBody.className = "detail-accordion-body vacancy-full-description";
  descBody.textContent = String(vac.description || "").trim() || "Описание вакансии отсутствует.";
  descAcc.appendChild(descBody);
  body.appendChild(descAcc);

  const hasDialogData = Boolean((vac.dialog_log || "").trim() || (vac.user_notes || "").trim());
  const dlgAcc = document.createElement("details");
  dlgAcc.className = "detail-accordion";
  if (hasDialogData) dlgAcc.open = true;
  const dlgSum = document.createElement("summary");
  const dlSpan1 = document.createElement("span");
  dlSpan1.textContent = "💬 Диалог с HR и личные заметки";
  const dlSpan2 = document.createElement("span");
  dlSpan2.className = "letter-save-status";
  dlSpan2.textContent = hasDialogData ? "есть записи ▾" : "развернуть ▾";
  dlgSum.appendChild(dlSpan1);
  dlgSum.appendChild(dlSpan2);
  dlgAcc.appendChild(dlgSum);

  const dlgWrap = document.createElement("div");
  dlgWrap.className = "detail-accordion-body";
  dlgWrap.appendChild(buildVacancyDialogBody(vac));
  dlgAcc.appendChild(dlgWrap);
  body.appendChild(dlgAcc);

  pane.appendChild(body);
}

function renderMasterListOnly(items) {
  const listEl = $("vacanciesList");
  if (!listEl) return;
  listEl.textContent = "";
  if (!items || !items.length) {
    const empty = document.createElement("div");
    empty.className = "vac-empty";
    empty.textContent = "Нет вакансий по выбранным фильтрам.";
    listEl.appendChild(empty);
    return;
  }
  const sel = findSelectedVacancy();
  const activeKey = sel ? getVacKey(sel) : "";
  for (const vac of items) {
    listEl.appendChild(renderVacancyMasterRow(vac, getVacKey(vac) === activeKey));
  }
}

function renderVacanciesWorkspace(items) {
  const listEl = $("vacanciesList");
  if (!listEl) return;
  listEl.textContent = "";

  if (!items || !items.length) {
    selectedVacancyKey = "";
    const empty = document.createElement("div");
    empty.className = "vac-empty";
    empty.textContent = vacStatusFilter === "new"
      ? "🎉 Все новые вакансии разобраны!"
      : "Нет вакансий по текущим фильтрам.";
    listEl.appendChild(empty);
    renderVacancyCard(null);
    return;
  }

  const chosen = findSelectedVacancy();
  selectedVacancyKey = chosen ? getVacKey(chosen) : getVacKey(items[0]);

  for (const vac of items) {
    listEl.appendChild(renderVacancyMasterRow(vac, getVacKey(vac) === selectedVacancyKey));
  }
  renderVacancyCard(chosen || items[0]);
}

function syncFlaggedFilterUI(suspiciousCount, highRiskCount) {
  const btn = $("flaggedFilterBtn");
  const cntEl = $("flaggedFilterCount");
  const sBtn = $("simpleFlaggedBtn");
  const sCntEl = $("simpleFlaggedCount");
  const totalFlagged = Number(suspiciousCount || 0) + Number(highRiskCount || 0);
  if (cntEl) cntEl.textContent = String(totalFlagged);
  if (sCntEl) sCntEl.textContent = String(totalFlagged);
  if (btn) {
    btn.classList.toggle("active", vacAuditFilter === "flagged");
    btn.title = `Сомнительные: ${Number(suspiciousCount || 0)}, высокий риск: ${Number(highRiskCount || 0)}`;
  }
  if (sBtn) {
    sBtn.classList.toggle("active", vacAuditFilter === "flagged");
  }
}

function toggleFlaggedFilter() {
  if (vacAuditFilter === "flagged") {
    const minScoreEl = $("vacMinScore");
    vacAuditFilter = (minScoreEl && minScoreEl.value === "0") ? "" : "passed";
  } else {
    vacAuditFilter = "flagged";
  }
  loadVacancies(false);
}

function syncScoreChipsUI(activeKey, numericVal) {
  document.querySelectorAll("#scoreChipsBar .score-chip").forEach((ch) => {
    ch.classList.toggle("active", ch.dataset.score === String(activeKey));
  });
  if ($("vacMinScoreRange") && Number.isFinite(numericVal)) {
    $("vacMinScoreRange").value = String(Math.max(0, Math.min(95, numericVal)));
  }
  if ($("vacMinScoreCustom") && Number.isFinite(numericVal)) {
    $("vacMinScoreCustom").value = String(Math.max(0, Math.min(100, numericVal)));
  }
  syncSimpleFilterControls();
}

function selectScoreChip(val, reload = true) {
  const strVal = String(val);
  vacCustomMinScore = null;
  const sel = $("vacMinScore");
  if (sel) {
    let opt = Array.from(sel.options).find((o) => o.value === strVal);
    if (!opt) {
      opt = document.createElement("option");
      opt.value = strVal;
      sel.appendChild(opt);
    }
    sel.value = strVal;
  }
  const numVal = strVal === "matching" ? profileMinScore : Number(strVal || 0);
  syncScoreChipsUI(strVal, numVal);
  vacAuditFilter = strVal === "0" ? "" : "passed";
  if (reload) loadVacancies(false);
}

function onScoreSliderInput(val) {
  const num = Math.max(0, Math.min(100, Number(val || 0)));
  if ($("vacMinScoreCustom")) $("vacMinScoreCustom").value = String(num);
}

function onScoreSliderCommit(val) {
  onScoreCustomInput(val);
}

function onScoreCustomInput(val) {
  const num = Math.max(0, Math.min(100, Math.round(Number(val || 0))));
  if (num === profileMinScore) {
    selectScoreChip("matching", true);
    return;
  }
  const standardChips = new Set(["0", "75", "85"]);
  if (standardChips.has(String(num))) {
    selectScoreChip(String(num), true);
    return;
  }
  vacCustomMinScore = num;
  syncScoreChipsUI("__custom__", num);
  vacAuditFilter = num === 0 ? "" : "passed";
  loadVacancies(false);
}

function onVacProfileFilterChange() {
  const el = $("vacProfileFilter");
  vacProfileFilterMode = el ? el.value : "__current__";
  loadVacancies(false);
}

function onMinScoreFilterChange() {
  const minScoreEl = $("vacMinScore");
  vacCustomMinScore = null;
  if (minScoreEl && minScoreEl.value === "0") {
    vacAuditFilter = "";
    syncScoreChipsUI("0", 0);
  } else {
    vacAuditFilter = "passed";
    const v = minScoreEl ? minScoreEl.value : "matching";
    syncScoreChipsUI(v, v === "matching" ? profileMinScore : Number(v || 65));
  }
  loadVacancies(false);
}

async function loadVacancies(showToast = false) {
  flushPendingLetterAutosave();
  const params = new URLSearchParams();
  if (vacMode) params.set("mode", vacMode);
  if (vacStatusFilter && vacStatusFilter !== "all") params.set("user_status", vacStatusFilter);

  if (vacProfileFilterMode === "__all__") {
    params.set("profile_id", "__all__");
  } else if (vacProfileFilterMode && vacProfileFilterMode !== "__current__") {
    params.set("profile_id", vacProfileFilterMode);
  } else {
    const curPid = ($("profile_id") && $("profile_id").value.trim()) || lastSavedProfileId;
    if (curPid) params.set("profile_id", curPid);
  }

  const minScoreEl = $("vacMinScore");
  if (vacAuditFilter === "flagged") {
    params.set("audit_verdict", "flagged");
    params.set("min_score", "0");
  } else if (vacCustomMinScore !== null) {
    params.set("min_score", String(vacCustomMinScore));
    if (vacCustomMinScore > 0) params.set("audit_verdict", "passed");
  } else if (minScoreEl) {
    if (minScoreEl.value === "matching") {
      params.set("min_score", "matching");
      params.set("audit_verdict", "passed");
    } else if (Number(minScoreEl.value) > 0) {
      params.set("min_score", minScoreEl.value);
      params.set("audit_verdict", "passed");
    }
  }
  const srcEl = $("vacSourceFilter");
  if (srcEl && srcEl.value) params.set("source", srcEl.value);
  const sortEl = $("vacSortSelect");
  if (sortEl && sortEl.value) params.set("sort", sortEl.value);
  const qEl = $("vacSearchInput");
  if (qEl && qEl.value.trim()) params.set("q", qEl.value.trim());

  try {
    const r = await fetch(`/api/vacancies?${params.toString()}`);
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
    vacMode = d.mode || "db";
    vacItemsCache = d.items || [];
    if (d.profile_names && typeof d.profile_names === "object") {
      profileNamesMap = { ...profileNamesMap, ...d.profile_names };
    }
    if (d.strict_precheck !== undefined) profileStrictPrecheck = Boolean(d.strict_precheck);
    if (d.scheduler_info && typeof d.scheduler_info === "object") {
      vacSchedulerInfoCache = d.scheduler_info;
    }
    updateMatchingScoreOption(d.profile_min_score ?? profileMinScore);
    updateModeButtons(vacMode, Boolean(d.has_db), Boolean(d.has_dry_run));
    syncFlaggedFilterUI(d.suspicious_count || 0, d.high_risk_count || 0);
    renderMiniFunnelStrip(d.funnel_summary || d.counts || {}, d.new_matching_count);
    renderFunnelBar(d.filtered_counts || d.counts || {});
    updateSourceFilterOptions(d.sources || []);
    updateVacsBadge(d.new_matching_count || 0);
    syncSimpleFilterControls();

    const compactCnt = $("vacCompactCounter");
    if (compactCnt) {
      const modeTag = vacMode === "dry_run" ? "dry-run · " : "";
      compactCnt.textContent = `${modeTag}показано ${vacItemsCache.length}`;
    }

    renderVacanciesWorkspace(vacItemsCache);
    if (showToast) toast(`Список обновлён (${vacItemsCache.length}).`);
  } catch (e) {
    if (showToast) toast("Ошибка загрузки вакансий: " + e.message);
  }
}

/* ==========================================================================
   Запуск радара, фоновый опрос логов и инициализация
   ========================================================================== */

async function runRadar(dryRun, limit, targetMatches = null, forceAllActive = null) {
  $("dryBtn").disabled = true;
  $("runBtn").disabled = true;
  const saved = await saveSettings(false);
  if (!saved || !saved.ok) {
    $("dryBtn").disabled = false;
    $("runBtn").disabled = false;
    return;
  }
  lastRunWasDry = Boolean(dryRun);
  const advScope = $("advRunScope") ? $("advRunScope").value : "current";
  const runAll = forceAllActive !== null ? Boolean(forceAllActive) : (advScope === "all_active");
  try {
    const res = await postJson("/api/run", {
      dry_run: dryRun,
      limit,
      target_matches: targetMatches,
      run_all_active: runAll,
      profile_id: runAll ? "__all__" : (saved.profile_id || $("profile_id").value || "").trim(),
    });
    toast(res.message);
    await pollLogs();
  } catch (e) {
    $("dryBtn").disabled = false;
    $("runBtn").disabled = false;
    toast("Ошибка: " + e.message);
    await pollLogs();
  }
}

async function syncGithub() {
  const btn = $("syncGithubBtn");
  if (btn) btn.disabled = true;
  const saved = await saveSettings(false);
  if (!saved || !saved.ok) {
    if (btn) btn.disabled = false;
    return;
  }
  toast("Синхронизация с GitHub...");
  try {
    const res = await postJson("/api/sync-github", {});
    toast(res.message || "Синхронизация с GitHub завершена.");
    await pollLogs();
  } catch (e) {
    toast("Ошибка: " + e.message);
    await pollLogs();
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function pullDbFromGithub() {
  const btn = $("pullDbBtn");
  if (btn) btn.disabled = true;
  toast("Подтягиваем vacancies.db с GitHub...");
  try {
    const res = await postJson("/api/pull-db", {});
    toast(res.message || "База обновлена с GitHub.");
    await loadVacancies(true);
    await pollLogs();
  } catch (e) {
    toast("Предупреждение: " + e.message);
    await pollLogs();
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function shutdownApp() {
  flushPendingLetterAutosave();
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  await postJson("/api/shutdown", {}).catch(() => {});
  toast("Сервер остановлен. Вкладку можно закрыть.");
  appendLocalLog("[SYS] Локальный сервер остановлен.");
}

async function pollLogs() {
  try {
    const r = await fetch("/api/logs");
    const d = await r.json();
    const isRunning = Boolean(d.running);
    if ($("dryBtn")) $("dryBtn").disabled = isRunning;
    if ($("runBtn")) $("runBtn").disabled = isRunning;
    if (d.logs.length !== lastLogCount) {
      lastLogCount = d.logs.length;
      const box = $("logBox");
      if (box) {
        box.textContent = d.logs.join("\n") || box.textContent;
        box.scrollTop = box.scrollHeight;
      }
    }
    if (wasRunning && !isRunning) {
      if (lastRunWasDry === true) vacMode = "dry_run";
      else if (lastRunWasDry === false) vacMode = "db";
      await refreshSourceHealth();
      if (waitingSimpleSearchRun) {
        waitingSimpleSearchRun = false;
        const stBox = $("simpleRunStatusBox");
        if (stBox) stBox.textContent = "✅ Поиск завершён! Открываю найденные вакансии.";
        const onbProg = $("onbSearchProgress");
        if (onbProg) onbProg.classList.add("hidden");
        const onbStartBtn = $("onbStartSearchBtn");
        if (onbStartBtn) onbStartBtn.disabled = false;
        if (onboardingOpen) closeOnboardingWizard(true);
        else activateTab("vacs");
      } else {
        loadVacancies(false);
      }
    }
    wasRunning = isRunning;
    tgPollerPollTick += 1;
    if (tgPollerPollTick >= 8) {
      tgPollerPollTick = 0;
      await refreshTgPollerStatus();
    }
  } catch (_) {}
}

let tgPollerState = { running: false, autostart: false, configured: false, pid: null };
let tgPollerPollTick = 0;

function renderTgPollerStatus(st) {
  if (st && typeof st === "object") {
    tgPollerState = {
      running: Boolean(st.running),
      autostart: Boolean(st.autostart),
      configured: Boolean(st.configured),
      pid: st.pid || null,
    };
  }
  const running = tgPollerState.running;
  const autostart = tgPollerState.autostart;
  const statusText = running
    ? "🟢 Фон Telegram-кнопок активен"
    : "⚪ Фон Telegram-кнопок выключен";
  const btnLabel = running ? "Остановить" : "Запустить";

  for (const suffix of ["Adv", "Simple"]) {
    const stEl = $(`tgPollerStatus${suffix}`);
    if (stEl) {
      stEl.textContent = statusText;
      stEl.classList.toggle("is-on", running);
      stEl.title = running && tgPollerState.pid ? `PID: ${tgPollerState.pid}` : "";
    }
    const badgeEl = $(`tgPollerAutoBadge${suffix}`);
    if (badgeEl) {
      badgeEl.classList.toggle("hidden", !autostart);
    }
    const btnEl = $(`tgPollerToggleBtn${suffix}`);
    if (btnEl) {
      btnEl.textContent = btnLabel;
      btnEl.disabled = false;
    }
    const cbEl = $(`tgPollerAutostart${suffix}`);
    if (cbEl) {
      cbEl.checked = autostart;
    }
  }
}

async function refreshTgPollerStatus() {
  try {
    const r = await fetch("/api/tg-poller/status");
    if (!r.ok) return;
    const d = await r.json();
    if (d && d.ok !== false) renderTgPollerStatus(d);
  } catch (_) {}
}

async function toggleTgPoller() {
  const action = tgPollerState.running ? "stop" : "start";
  for (const suffix of ["Adv", "Simple"]) {
    const btnEl = $(`tgPollerToggleBtn${suffix}`);
    if (btnEl) btnEl.disabled = true;
  }
  try {
    const r = await fetch("/api/tg-poller/toggle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
    });
    const d = await r.json();
    renderTgPollerStatus(d);
    if (d && d.message) toast(d.message);
    else if (d && d.error) toast(d.error);
  } catch (e) {
    toast("Ошибка управления фоном Telegram: " + e.message);
    renderTgPollerStatus(tgPollerState);
  }
  await pollLogs();
}

async function setTgPollerAutostart(enabled) {
  try {
    const r = await fetch("/api/tg-poller/autostart", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: Boolean(enabled) }),
    });
    const d = await r.json();
    renderTgPollerStatus(d);
    if (d && d.message) toast(d.message);
    else if (d && d.error) toast(d.error);
  } catch (e) {
    toast("Ошибка настройки автозапуска: " + e.message);
    await refreshTgPollerStatus();
  }
  await pollLogs();
}

async function init() {
  bindTabs();
  bindGlobalUiEvents();
  bindResumeDropzone();
  bindSimpleInputsSync();
  bindOnboardingEvents();
  const storedUiMode = loadStoredPref("jobradar_ui_mode", "simple");
  const initMode = storedUiMode === "advanced" ? "advanced" : "simple";
  vacStatusFilter = initMode === "simple" ? "new" : "all";
  setUiMode(initMode, false);
  const savedSort = loadStoredPref("jobradar_vac_sort", "urgent");
  vacSort = ["urgent", "score", "newest"].includes(savedSort) ? savedSort : "urgent";
  if ($("vacSortSelect")) $("vacSortSelect").value = vacSort;
  if ($("simpleVacSortSelect")) $("simpleVacSortSelect").value = vacSort;

  try {
    const r = await fetch("/api/state");
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    PRESETS = d.presets || {};
    MODELS = d.models || {};
    if (d.llm_catalog && typeof d.llm_catalog === "object") {
      LLM_CATALOG = { ...LLM_CATALOG, ...d.llm_catalog };
    }
    SOURCES = d.sources || [];
    if (typeof d.default_tz_offset === "number") DEFAULT_TZ = d.default_tz_offset;
    if (d.build_badge && $("buildBadge")) $("buildBadge").textContent = d.build_badge;
    if (d.dead_providers) sessionDeadProviders = d.dead_providers;

    const checksWrap = $("sourcesChecks");
    if (checksWrap) {
      checksWrap.textContent = "";
      for (const [k, title] of SOURCES) {
        const lbl = document.createElement("label");
        lbl.className = "chk";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.id = `src_${k}`;
        lbl.appendChild(cb);
        lbl.appendChild(document.createTextNode(" " + title));
        checksWrap.appendChild(lbl);
      }
    }

    fillForm(d.state || {});
    renderLearningRulesList(Array.isArray(d.learning_rules) ? d.learning_rules : []);
    renderLetterExamplesList(Array.isArray(d.letter_examples) ? d.letter_examples : []);
    updateReflectionCounterUI(d.unreflected_feedback_count ?? 0, d.auto_reflection_threshold ?? 5);
    if ($("newLearningRuleText")) {
      $("newLearningRuleText").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          addLearningRuleFromProfile();
        }
      });
    }
    if (Array.isArray(d.profiles)) {
      renderProfilesSelect(d.profiles, (d.state && d.state.profile_id) || "my_track");
    }
    if (Array.isArray(d.source_health)) {
      renderSourceHealth(d.source_health);
    }
    if ($("vacSearchInput")) {
      $("vacSearchInput").addEventListener("input", () => {
        if ($("simpleVacSearchInput") && $("simpleVacSearchInput").value !== $("vacSearchInput").value) {
          $("simpleVacSearchInput").value = $("vacSearchInput").value;
        }
        clearTimeout(vacSearchTimer);
        vacSearchTimer = setTimeout(() => loadVacancies(false), 240);
      });
    }
    if ($("simpleVacSearchInput")) {
      $("simpleVacSearchInput").addEventListener("input", () => {
        if ($("vacSearchInput") && $("vacSearchInput").value !== $("simpleVacSearchInput").value) {
          $("vacSearchInput").value = $("simpleVacSearchInput").value;
        }
        clearTimeout(vacSearchTimer);
        vacSearchTimer = setTimeout(() => loadVacancies(false), 240);
      });
    }
    await pollLogs();
    await refreshTgPollerStatus();
    await loadVacancies(false);
    refreshOnboardingVisualState();

    const hasKey = hasConfiguredLlmKey();
    const hasResume = hasConfiguredResumeProfile();
    if (uiMode === "simple" && !onboardingDismissed && (!hasKey || !hasResume)) {
      openOnboardingWizard(!hasKey ? 1 : 2);
    } else if (hasKey && (vacItemsCache.length > 0 || vacFunnelSummaryCache.applied > 0 || vacCountsCache.all > 0)) {
      activateTab("vacs");
    }
    pollTimer = setInterval(pollLogs, 1200);
  } catch (e) {
    toast("Ошибка инициализации GUI: " + e.message);
    appendLocalLog(`[ERR] Не удалось загрузить состояние: ${e.message}`);
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
