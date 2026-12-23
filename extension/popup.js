(() => {
  "use strict";

  const STORAGE_KEY_URL = "otklik_base_url";
  const DEFAULT_URL = "http://127.0.0.1:18765";
  const AUTO_DISCOVER_PORTS = [18765, 18766, 18767, 18768, 18769, 8765];
  const PING_TIMEOUT_MS = 2500;
  const DISCOVER_TIMEOUT_MS = 900;
  const ANALYZE_TIMEOUT_MS = 90000;

  const state = {
    baseUrl: DEFAULT_URL,
    userSetUrl: false,
    online: false,
    lastVacancyId: null,
    copyTimer: null
  };

  const el = {
    statusDot: document.getElementById("status-dot"),
    statusText: document.getElementById("status-text"),
    toggleSettingsBtn: document.getElementById("toggle-settings-btn"),
    settingsPanel: document.getElementById("settings-panel"),
    serverUrlInput: document.getElementById("server-url-input"),
    saveUrlBtn: document.getElementById("save-url-btn"),
    settingsHint: document.getElementById("settings-hint"),
    offlineBanner: document.getElementById("offline-banner"),
    retryBtn: document.getElementById("retry-btn"),
    openSettingsInlineBtn: document.getElementById("open-settings-inline-btn"),
    profileStrip: document.getElementById("profile-strip"),
    profileName: document.getElementById("profile-name"),
    analyzeBtn: document.getElementById("analyze-btn"),
    loadingBox: document.getElementById("loading-box"),
    loadingText: document.getElementById("loading-text"),
    errorBox: document.getElementById("error-box"),
    errorText: document.getElementById("error-text"),
    resultBox: document.getElementById("result-box"),
    resTitle: document.getElementById("res-title"),
    resCompany: document.getElementById("res-company"),
    resScoreBadge: document.getElementById("res-score-badge"),
    resVerdict: document.getElementById("res-verdict"),
    resExistingTag: document.getElementById("res-existing-tag"),
    resSummary: document.getElementById("res-summary"),
    resPros: document.getElementById("res-pros"),
    resCons: document.getElementById("res-cons"),
    resLetter: document.getElementById("res-letter"),
    copyLetterBtn: document.getElementById("copy-letter-btn"),
    copyFeedback: document.getElementById("copy-feedback"),
    openOtklikBtn: document.getElementById("open-otklik-btn")
  };

  function cleanDashes(value) {
    let s = String(value || "");
    if (!s) return "";
    s = s.replace(/(\d)\s*[\u2014\u2013]\s*(\d)/g, "$1-$2");
    s = s.replace(/\s*[\u2014\u2013]\s*/g, " - ");
    return s.trim();
  }

  function normalizeBaseUrl(raw) {
    const trimmed = String(raw || "").trim().replace(/\/+$/, "");
    if (!trimmed) return "";
    let parsed;
    try {
      parsed = new URL(trimmed);
    } catch (_err) {
      return "";
    }
    if (parsed.protocol !== "http:") return "";
    if (parsed.hostname !== "127.0.0.1" && parsed.hostname !== "localhost") return "";
    return parsed.origin;
  }

  function storageGet(key) {
    return new Promise((resolve) => {
      try {
        chrome.storage.local.get([key], (res) => {
          resolve(res ? res[key] : undefined);
        });
      } catch (_err) {
        resolve(undefined);
      }
    });
  }

  function storageSet(obj) {
    return new Promise((resolve) => {
      try {
        chrome.storage.local.set(obj, () => resolve());
      } catch (_err) {
        resolve();
      }
    });
  }

  async function fetchJsonWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(url, { ...options, signal: controller.signal });
      const text = await response.text();
      let data = {};
      if (text) {
        try {
          data = JSON.parse(text);
        } catch (_err) {
          data = {};
        }
      }
      return { ok: response.ok, status: response.status, data };
    } finally {
      clearTimeout(timer);
    }
  }

  function setStatus(mode, text) {
    el.statusDot.classList.remove("is-online", "is-offline", "is-checking");
    el.statusDot.classList.add(mode);
    el.statusText.textContent = cleanDashes(text);
  }

  function showError(message) {
    el.errorText.textContent = cleanDashes(message);
    el.errorBox.classList.remove("hidden");
  }

  function hideError() {
    el.errorBox.classList.add("hidden");
    el.errorText.textContent = "";
  }

  function setLoading(isLoading, text = "Читаем страницу и оцениваем совпадение...") {
    el.loadingText.textContent = cleanDashes(text);
    el.loadingBox.classList.toggle("hidden", !isLoading);
    el.analyzeBtn.disabled = isLoading;
  }

  function applyOfflineUi() {
    state.online = false;
    setStatus("is-offline", "Отклик не подключён");
    el.offlineBanner.classList.remove("hidden");
    el.profileStrip.classList.add("hidden");
  }

  function applyOnlineUi(pingData) {
    state.online = true;
    const version = pingData && pingData.version ? `v${pingData.version}` : "";
    setStatus("is-online", version ? `Подключено (${version})` : "Подключено");
    el.offlineBanner.classList.add("hidden");

    const activeProfile = cleanDashes(
      (pingData && (pingData.active_profile || pingData.active_profile_id)) || ""
    );
    if (activeProfile) {
      el.profileName.textContent = activeProfile;
      el.profileStrip.classList.remove("hidden");
    } else {
      el.profileStrip.classList.add("hidden");
    }
  }

  async function tryPing(baseUrl, timeoutMs = PING_TIMEOUT_MS) {
    try {
      const res = await fetchJsonWithTimeout(
        `${baseUrl}/api/v4/clipper/ping`,
        { method: "GET" },
        timeoutMs
      );
      if (res.ok && res.data && res.data.ok === true && res.data.app === "Otklik") {
        return res.data;
      }
      return null;
    } catch (_err) {
      return null;
    }
  }

  async function discoverOtklikUrl(excludeUrl) {
    const candidates = AUTO_DISCOVER_PORTS.map((port) => `http://127.0.0.1:${port}`).filter(
      (url) => url !== excludeUrl
    );
    const results = await Promise.all(
      candidates.map(async (url) => {
        const data = await tryPing(url, DISCOVER_TIMEOUT_MS);
        return data ? { url, data } : null;
      })
    );
    return results.find(Boolean) || null;
  }

  async function checkConnection() {
    setStatus("is-checking", "Проверка подключения...");
    hideError();

    const primary = await tryPing(state.baseUrl, PING_TIMEOUT_MS);
    if (primary) {
      applyOnlineUi(primary);
      return true;
    }

    const found = await discoverOtklikUrl(state.baseUrl);
    if (found) {
      state.baseUrl = found.url;
      el.serverUrlInput.value = found.url;
      await storageSet({ [STORAGE_KEY_URL]: found.url });
      applyOnlineUi(found.data);
      return true;
    }

    applyOfflineUi();
    return false;
  }

  function fillList(ulElement, items, emptyFallback) {
    while (ulElement.firstChild) {
      ulElement.removeChild(ulElement.firstChild);
    }
    const cleanItems = Array.isArray(items)
      ? items.map((x) => cleanDashes(x)).filter(Boolean)
      : [];
    const listToRender = cleanItems.length > 0 ? cleanItems : [emptyFallback];
    for (const item of listToRender) {
      const li = document.createElement("li");
      li.textContent = item;
      ulElement.appendChild(li);
    }
  }

  function renderResult(data) {
    const score = Math.max(0, Math.min(100, Number(data.score) || 0));
    state.lastVacancyId = data.vacancy_id || null;

    el.resTitle.textContent = cleanDashes(data.title || "Вакансия без названия");
    el.resCompany.textContent = cleanDashes(data.company || "Прямой работодатель");
    el.resScoreBadge.textContent = `${score}%`;

    el.resScoreBadge.classList.remove("score-high", "score-mid", "score-low");
    if (score >= 75) {
      el.resScoreBadge.classList.add("score-high");
    } else if (score >= 55) {
      el.resScoreBadge.classList.add("score-mid");
    } else {
      el.resScoreBadge.classList.add("score-low");
    }

    el.resVerdict.textContent = cleanDashes(data.verdict || "Оценка готова");
    el.resExistingTag.classList.toggle("hidden", !data.already_existed);
    el.resSummary.textContent = cleanDashes(data.summary || "");

    fillList(
      el.resPros,
      data.pros,
      "Явные совпадения не выделены автоматически."
    );
    fillList(
      el.resCons,
      data.cons,
      "Критичных рисков по тексту не найдено."
    );

    const letter = cleanDashes(data.cover_letter || "");
    el.resLetter.value = letter;
    el.copyLetterBtn.disabled = !letter;

    el.resultBox.classList.remove("hidden");
  }

  function getActiveTab() {
    return new Promise((resolve, reject) => {
      chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
        const err = chrome.runtime.lastError;
        if (err) {
          reject(new Error(err.message));
          return;
        }
        resolve(tabs && tabs[0] ? tabs[0] : null);
      });
    });
  }

  async function extractCurrentTab(tabId) {
    const results = await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"]
    });
    if (!results || !results[0] || !results[0].result) {
      throw new Error("Не удалось прочитать содержимое вкладки.");
    }
    return results[0].result;
  }

  async function onAnalyzeClick() {
    hideError();
    el.resultBox.classList.add("hidden");
    setLoading(true, "Читаем страницу вакансии...");

    try {
      const tab = await getActiveTab();
      if (!tab || !tab.id || !tab.url) {
        throw new Error("Откройте страницу вакансии в активной вкладке.");
      }
      if (!/^https?:\/\//i.test(tab.url)) {
        throw new Error("Эта страница системная. Откройте вакансию на http/https сайте.");
      }

      const extracted = await extractCurrentTab(tab.id);
      if (!extracted.title && !extracted.raw_text) {
        throw new Error("На странице не найден текст вакансии.");
      }

      setLoading(true, "Оцениваем совпадение и готовим письмо...");
      const payload = {
        title: extracted.title || "",
        company: extracted.company || "",
        url: extracted.url || tab.url,
        salary_text: extracted.salary || "",
        raw_text: extracted.raw_text || "",
        generate_letter: true
      };

      const res = await fetchJsonWithTimeout(
        `${state.baseUrl}/api/v4/clipper/analyze`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        },
        ANALYZE_TIMEOUT_MS
      );

      if (!res.ok || !res.data || !res.data.ok) {
        const msg =
          (res.data && res.data.error) ||
          `Локальный Отклик вернул ошибку (код ${res.status}).`;
        throw new Error(msg);
      }

      applyOnlineUi({ active_profile: el.profileName.textContent });
      renderResult(res.data);
    } catch (err) {
      if (err && err.name === "AbortError") {
        showError("Истекло время ожидания ответа от Отклика. Попробуйте ещё раз.");
      } else if (err && /Failed to fetch|NetworkError/i.test(String(err.message || ""))) {
        applyOfflineUi();
        showError("Не удалось подключиться к локальному Отклику.");
      } else {
        showError((err && err.message) || "Ошибка при оценке вакансии.");
      }
    } finally {
      setLoading(false);
    }
  }

  async function onSaveUrl() {
    const normalized = normalizeBaseUrl(el.serverUrlInput.value);
    if (!normalized) {
      el.settingsHint.textContent =
        "Укажите корректный локальный адрес, например http://127.0.0.1:18765.";
      return;
    }
    state.baseUrl = normalized;
    state.userSetUrl = true;
    el.serverUrlInput.value = normalized;
    el.settingsHint.textContent =
      "Адрес сохранён. Проверяем соединение с локальным Откликом.";
    await storageSet({ [STORAGE_KEY_URL]: normalized });
    await checkConnection();
  }

  async function onCopyLetter() {
    const text = el.resLetter.value || "";
    if (!text) return;
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (_err) {
      el.resLetter.select();
      try {
        copied = document.execCommand("copy");
      } catch (_err2) {
        copied = false;
      }
    }
    if (copied) {
      el.copyFeedback.textContent = "Скопировано";
      el.copyFeedback.classList.remove("hidden");
      if (state.copyTimer) clearTimeout(state.copyTimer);
      state.copyTimer = setTimeout(() => {
        el.copyFeedback.classList.add("hidden");
      }, 2200);
    } else {
      showError("Не удалось скопировать текст. Выделите письмо и нажмите Ctrl+C.");
    }
  }

  function onOpenOtklik() {
    const target = state.lastVacancyId
      ? `${state.baseUrl}/?vacancy=${encodeURIComponent(String(state.lastVacancyId))}`
      : state.baseUrl;
    chrome.tabs.create({ url: target });
  }

  function toggleSettings(forceOpen) {
    const shouldOpen =
      typeof forceOpen === "boolean"
        ? forceOpen
        : el.settingsPanel.classList.contains("hidden");
    el.settingsPanel.classList.toggle("hidden", !shouldOpen);
  }

  async function init() {
    const savedUrl = await storageGet(STORAGE_KEY_URL);
    const normSaved = normalizeBaseUrl(savedUrl);
    if (normSaved) {
      state.baseUrl = normSaved;
      state.userSetUrl = true;
    }
    el.serverUrlInput.value = state.baseUrl;

    el.toggleSettingsBtn.addEventListener("click", () => toggleSettings());
    el.openSettingsInlineBtn.addEventListener("click", () => toggleSettings(true));
    el.saveUrlBtn.addEventListener("click", onSaveUrl);
    el.retryBtn.addEventListener("click", checkConnection);
    el.analyzeBtn.addEventListener("click", onAnalyzeClick);
    el.copyLetterBtn.addEventListener("click", onCopyLetter);
    el.openOtklikBtn.addEventListener("click", onOpenOtklik);
    el.serverUrlInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        onSaveUrl();
      }
    });

    await checkConnection();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
