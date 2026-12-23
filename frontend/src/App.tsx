import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api/client";
import type {
  AppSection,
  AppStateResponse,
  GuiFormState,
  LearningRule,
  LetterExample,
  ThemeMode,
  UpdateStatusResponse,
  VacanciesResponse,
  VacancyItem,
} from "./api/types";
import { Sidebar, type InboxFilters } from "./components/layout/Sidebar";
import { ToastHost, type SimpleToast, type UndoSkipState } from "./components/layout/ToastHost";
import { UpdateModal } from "./components/layout/UpdateModal";
import { InboxView } from "./components/inbox/InboxView";
import { LinkedInPasteModal } from "./components/inbox/LinkedInPasteModal";
import { ApplicationsView, type AppsFilterPill } from "./components/applications/ApplicationsView";
import { MarketInsightsView } from "./components/insights/MarketInsightsView";
import { ResumeRecommendationsModal } from "./components/insights/ResumeRecommendationsModal";
import { ResumeFromScratchModal } from "./components/insights/ResumeFromScratchModal";
import { SettingsView, type SettingsTabId } from "./components/settings/SettingsView";
import { OnboardingWizard } from "./components/onboarding/OnboardingWizard";
import { detectBrowserTzOffsetHours } from "./utils/v4";

function getInitialTheme(): ThemeMode {
  const fromDom = document.documentElement.dataset.theme;
  if (fromDom === "dark" || fromDom === "light") return fromDom;
  try {
    const saved = localStorage.getItem("otklik_theme");
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // ignore
  }
  return "light";
}

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName.toLowerCase();
  return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
}

export const App: React.FC = () => {
  const [theme, setTheme] = useState<ThemeMode>(getInitialTheme);
  const [section, setSection] = useState<AppSection>("inbox");
  const [settingsInitialTab, setSettingsInitialTab] = useState<SettingsTabId>("profile");
  const [appsInitialFilter, setAppsInitialFilter] = useState<AppsFilterPill>("all");

  const [appState, setAppState] = useState<AppStateResponse | null>(null);
  const [form, setForm] = useState<GuiFormState | null>(null);
  const [initialLoading, setInitialLoading] = useState(true);
  const [savingForm, setSavingForm] = useState(false);

  const [showOnboarding, setShowOnboarding] = useState(false);
  const [onboardingDismissed, setOnboardingDismissed] = useState(false);
  const [resumeRecModalOpen, setResumeRecModalOpen] = useState(false);
  const [resumeScratchModalOpen, setResumeScratchModalOpen] = useState(false);
  const [manualImportModalOpen, setManualImportModalOpen] = useState(false);
  const [updateStatus, setUpdateStatus] = useState<UpdateStatusResponse | null>(null);
  const [updateModalOpen, setUpdateModalOpen] = useState(false);
  const [checkingUpdates, setCheckingUpdates] = useState(false);

  const [vacData, setVacData] = useState<VacanciesResponse | null>(null);
  const [inboxLoading, setInboxLoading] = useState(false);
  const [selectedVacId, setSelectedVacId] = useState<number | null>(null);
  const [filters, setFilters] = useState<InboxFilters>({
    q: "",
    minScore: 65,
    source: "all",
    includeBorderline: false,
    sort: "urgent",
  });

  const [isPipelineRunning, setIsPipelineRunning] = useState(false);
  const [pipelineLogLine, setPipelineLogLine] = useState("");
  const [triggerAction, setTriggerAction] = useState<{
    type: "apply" | "copy_ai" | "rewrite" | "deep_check";
    seq: number;
  } | null>(null);

  const [toast, setToast] = useState<SimpleToast | null>(null);
  const [undoSkip, setUndoSkip] = useState<UndoSkipState | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const undoTimerRef = useRef<number | null>(null);
  const lastSkippedRef = useRef<VacancyItem | null>(null);
  const preRunInboxCountRef = useRef<number | null>(null);

  const notify = useCallback((message: string, tone: "info" | "success" | "error" = "info") => {
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    setToast({ id: String(Date.now()), message, tone });
    toastTimerRef.current = window.setTimeout(() => setToast(null), 3500);
  }, []);

  const applyTheme = useCallback((next: ThemeMode) => {
    setTheme(next);
    document.documentElement.dataset.theme = next;
    document.documentElement.classList.toggle("dark", next === "dark");
    document.documentElement.style.colorScheme = next;
    try {
      localStorage.setItem("otklik_theme", next);
    } catch {
      // ignore
    }
  }, []);

  const loadAppState = useCallback(async (profileId?: string) => {
    const data = await api.getState(profileId);
    const detectedTz = detectBrowserTzOffsetHours();
    const hydratedState: GuiFormState = {
      ...data.state,
      tz_offset_hours:
        typeof data.state.tz_offset_hours === "number" ? data.state.tz_offset_hours : detectedTz,
    };
    setAppState({ ...data, state: hydratedState });
    setForm(hydratedState);
    setFilters((prev) => ({
      ...prev,
      minScore: prev.includeBorderline ? prev.minScore : hydratedState.min_score || 65,
    }));

    const hasKey = Boolean(
      hydratedState.api_key?.trim() ||
        hydratedState.llm_providers?.some((p) => p.enabled && (p.api_key?.trim() || p.provider === "ollama")),
    );
    const hasBio = Boolean(hydratedState.bio?.trim());
    if (!hasKey || !hasBio) {
      setShowOnboarding((prev) => prev || true);
    }
    return data;
  }, []);

  const loadInbox = useCallback(
    async (overrideFilters?: InboxFilters, profileIdOverride?: string): Promise<VacanciesResponse | null> => {
      const f = overrideFilters || filters;
      const pid = profileIdOverride ?? form?.profile_id;
      setInboxLoading(true);
      try {
        const res = await api.getVacancies({
          user_status: "new",
          min_score: f.minScore,
          source: f.source !== "all" ? f.source : undefined,
          q: f.q.trim() || undefined,
          audit_verdict: f.includeBorderline ? "all" : "passed",
          sort: f.sort,
          profile_id: pid,
          limit: 200,
        });
        setVacData(res);
        setSelectedVacId((cur) => {
          if (cur && res.items.some((it) => it.id === cur)) return cur;
          return res.items[0]?.id ?? null;
        });
        return res;
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось загрузить входящие", "error");
        return null;
      } finally {
        setInboxLoading(false);
      }
    },
    [filters, form?.profile_id, notify],
  );

  // Первичная загрузка
  useEffect(() => {
    let active = true;
    (async () => {
      try {
        const st = await loadAppState();
        if (!active) return;
        const initFilters: InboxFilters = {
          q: "",
          minScore: st.state.min_score || 65,
          source: "all",
          includeBorderline: false,
          sort: "urgent",
        };
        setFilters(initFilters);
        await loadInbox(initFilters, st.state.profile_id);
        const logSnap = await api.getLogs().catch(() => null);
        if (logSnap && active) {
          setIsPipelineRunning(Boolean(logSnap.running));
          if (logSnap.logs?.length) setPipelineLogLine(logSnap.logs[logSnap.logs.length - 1]);
        }
        // Тихая фоновая проверка обновлений без всплывающих окон при старте
        void api
          .getUpdateStatus(false)
          .then((upd) => {
            if (active && upd) setUpdateStatus(upd);
          })
          .catch(() => null);
      } catch (err) {
        if (active) notify(err instanceof Error ? err.message : "Ошибка загрузки данных", "error");
      } finally {
        if (active) setInitialLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  // Перезагрузка очереди при изменении фильтров
  useEffect(() => {
    if (initialLoading || !form) return;
    const delay = filters.q ? 220 : 0;
    const t = window.setTimeout(() => {
      void loadInbox(filters, form.profile_id);
    }, delay);
    return () => window.clearTimeout(t);
  }, [filters.q, filters.minScore, filters.source, filters.includeBorderline, filters.sort]);

  // Поллинг активного сбора с итоговым тостом по количеству новых вакансий
  useEffect(() => {
    if (!isPipelineRunning) return;
    const id = window.setInterval(async () => {
      try {
        const res = await api.getLogs();
        if (res.logs?.length) {
          setPipelineLogLine(res.logs[res.logs.length - 1]);
        }
        if (!res.running) {
          setIsPipelineRunning(false);
          setPipelineLogLine("");
          const prevCount = preRunInboxCountRef.current;
          preRunInboxCountRef.current = null;
          const fresh = await loadInbox();
          await loadAppState(form?.profile_id);
          const nextCount = fresh?.new_matching_count ?? fresh?.items.length ?? 0;
          const delta = prevCount !== null ? Math.max(0, nextCount - prevCount) : 0;
          if (delta > 0) {
            notify(`Поиск завершён: найдено +${delta}`, "success");
          } else {
            notify("Поиск завершён: новых вакансий пока нет", "info");
          }
        }
      } catch {
        // ignore
      }
    }, 2200);
    return () => window.clearInterval(id);
  }, [isPipelineRunning, form?.profile_id, loadInbox, loadAppState, notify]);

  const vacancies = vacData?.items ?? [];
  const activeVacancy = useMemo(
    () => vacancies.find((v) => v.id === selectedVacId) || vacancies[0] || null,
    [vacancies, selectedVacId],
  );

  const selectNextAfter = useCallback((list: VacancyItem[], removedId: number): number | null => {
    const idx = list.findIndex((v) => v.id === removedId);
    if (idx === -1) return list[0]?.id ?? null;
    const next = list[idx + 1] || list[idx - 1];
    return next ? next.id : null;
  }, []);

  const handleVacancyUpdated = useCallback((updated: VacancyItem) => {
    setVacData((prev) =>
      prev
        ? {
            ...prev,
            items: prev.items.map((it) => (it.id === updated.id ? updated : it)),
          }
        : prev,
    );
  }, []);

  const handleConfirmApplied = useCallback(
    async (vac: VacancyItem) => {
      const nextId = selectNextAfter(vacancies, vac.id);
      setVacData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.filter((it) => it.id !== vac.id),
              new_matching_count: Math.max(0, prev.new_matching_count - 1),
              counts: {
                ...prev.counts,
                new: Math.max(0, (prev.counts.new || 1) - 1),
                applied: (prev.counts.applied || 0) + 1,
              },
            }
          : prev,
      );
      setSelectedVacId(nextId);
      try {
        const res = await api.updateFeedback({
          id: vac.id,
          url: vac.url,
          user_status: "applied",
        });
        setVacData((prev) =>
          prev ? { ...prev, counts: res.counts, new_matching_count: res.new_matching_count } : prev,
        );
        setAppState((prev) =>
          prev ? { ...prev, unreflected_feedback_count: res.unreflected_feedback_count } : prev,
        );
        notify("Перенесено в Мои отклики", "success");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось сохранить отклик", "error");
        void loadInbox();
      }
    },
    [vacancies, selectNextAfter, notify, loadInbox],
  );

  const handleSkipVacancy = useCallback(
    async (vac: VacancyItem) => {
      const nextId = selectNextAfter(vacancies, vac.id);
      lastSkippedRef.current = vac;
      setVacData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.filter((it) => it.id !== vac.id),
              new_matching_count: Math.max(0, prev.new_matching_count - 1),
              counts: {
                ...prev.counts,
                new: Math.max(0, (prev.counts.new || 1) - 1),
                irrelevant: (prev.counts.irrelevant || 0) + 1,
              },
            }
          : prev,
      );
      setSelectedVacId(nextId);

      if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
      setUndoSkip({
        vacancyId: vac.id,
        title: vac.title,
        company: vac.company,
        expiresAt: Date.now() + 6000,
      });
      undoTimerRef.current = window.setTimeout(() => {
        setUndoSkip(null);
      }, 6000);

      try {
        const res = await api.updateFeedback({
          id: vac.id,
          url: vac.url,
          user_status: "irrelevant",
        });
        setVacData((prev) =>
          prev ? { ...prev, counts: res.counts, new_matching_count: res.new_matching_count } : prev,
        );
        setAppState((prev) =>
          prev ? { ...prev, unreflected_feedback_count: res.unreflected_feedback_count } : prev,
        );
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось скрыть вакансию", "error");
        void loadInbox();
      }
    },
    [vacancies, selectNextAfter, notify, loadInbox],
  );

  const handlePickSkipReason = useCallback(
    async (reasonLabel: string, ruleHint: string) => {
      if (!undoSkip) return;
      const vid = undoSkip.vacancyId;
      setUndoSkip((prev) => (prev ? { ...prev, reasonApplied: reasonLabel } : null));
      try {
        const res = await api.updateFeedback({
          id: vid,
          user_status: "irrelevant",
          feedback_reason: `${reasonLabel}: ${ruleHint}`,
        });
        setAppState((prev) =>
          prev ? { ...prev, unreflected_feedback_count: res.unreflected_feedback_count } : prev,
        );
      } catch {
        // ignore
      }
    },
    [undoSkip],
  );

  const handleUndoSkip = useCallback(async () => {
    const targetId = undoSkip?.vacancyId ?? lastSkippedRef.current?.id;
    if (!targetId) return;
    if (undoTimerRef.current) window.clearTimeout(undoTimerRef.current);
    setUndoSkip(null);
    try {
      await api.updateFeedback({ id: targetId, user_status: "new", feedback_reason: "" });
      await loadInbox();
      setSelectedVacId(targetId);
      lastSkippedRef.current = null;
      notify("Вакансия возвращена во Входящие", "info");
    } catch (err) {
      notify(err instanceof Error ? err.message : "Не удалось отменить скрытие", "error");
    }
  }, [undoSkip, loadInbox, notify]);

  const handleBlacklistCompany = useCallback(
    async (vac: VacancyItem) => {
      const companyName = (vac.company || "").trim();
      if (!companyName) {
        notify("У этой вакансии не указано название компании", "info");
        return;
      }
      try {
        const res = await api.updateCompanyBlacklistV4({
          action: "add",
          company: companyName,
          profile_id: vac.profile_id,
          id: vac.id,
          url: vac.url,
        });
        setForm((prev) => (prev ? { ...prev, company_blacklist: res.company_blacklist } : prev));
        notify(`Компания «${companyName}» скрыта навсегда`, "success");
        await loadInbox();
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось добавить компанию в ЧС", "error");
      }
    },
    [loadInbox, notify],
  );

  const handleDeleteLearningRule = useCallback(
    async (ruleId: number) => {
      try {
        const res = await api.deleteLearningRule(ruleId, form?.profile_id);
        setAppState((prev) => (prev ? { ...prev, learning_rules: res.rules || [] } : prev));
        notify("Правило удалено из памяти ИИ", "info");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось удалить правило", "error");
      }
    },
    [form?.profile_id, notify],
  );

  const handleSaveForm = useCallback(
    async (next?: GuiFormState, opts?: { silent?: boolean }): Promise<boolean> => {
      const target = next || form;
      if (!target) return false;
      setSavingForm(true);
      try {
        const res = await api.saveState(target, appState?.state.profile_id);
        setAppState((prev) => (prev ? { ...prev, state: target, profiles: res.profiles } : prev));
        if (!opts?.silent) {
          notify("Изменения сохранены", "success");
        }
        return true;
      } catch (err) {
        notify(err instanceof Error ? err.message : "Ошибка сохранения настроек", "error");
        return false;
      } finally {
        setSavingForm(false);
      }
    },
    [form, appState?.state.profile_id, notify],
  );

  const handleAddQueryToProfile = useCallback(
    async (query: string): Promise<boolean> => {
      if (!form) return false;
      const clean = query.trim();
      if (!clean) return false;
      const currentQueries = form.queries || [];
      if (currentQueries.some((q) => q.trim().toLowerCase() === clean.toLowerCase())) {
        notify(`Запрос «${clean}» уже есть в профиле`, "info");
        return true;
      }
      const nextForm: GuiFormState = {
        ...form,
        queries: [...currentQueries, clean],
      };
      setForm(nextForm);
      const ok = await handleSaveForm(nextForm, { silent: true });
      if (ok) {
        notify(`Запрос «${clean}» добавлен в профиль`, "success");
      } else {
        setForm(form);
      }
      return ok;
    },
    [form, handleSaveForm, notify],
  );

  const handleSwitchProfile = useCallback(
    async (profileId: string) => {
      try {
        const res = await api.switchProfile(profileId);
        setAppState((prev) =>
          prev
            ? {
                ...prev,
                state: res.state,
                learning_rules: res.learning_rules,
                letter_examples: res.letter_examples,
                unreflected_feedback_count: res.unreflected_feedback_count,
                auto_reflection_threshold: res.auto_reflection_threshold,
                profiles: res.profiles,
                source_health: res.source_health,
              }
            : prev,
        );
        setForm(res.state);
        const nextFilters: InboxFilters = {
          q: "",
          minScore: res.state.min_score || 65,
          source: "all",
          includeBorderline: false,
          sort: "urgent",
        };
        setFilters(nextFilters);
        await loadInbox(nextFilters, res.state.profile_id);
        notify(`Профиль переключён: ${res.state.profile_name}`, "info");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось переключить профиль", "error");
      }
    },
    [loadInbox, notify],
  );

  const handleCreateProfile = useCallback(
    async (name: string) => {
      try {
        const res = await api.createProfile(name);
        setForm(res.state);
        setAppState((prev) => (prev ? { ...prev, state: res.state, profiles: res.profiles } : prev));
        notify(`Создан профиль «${res.state.profile_name}»`, "success");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось создать профиль", "error");
      }
    },
    [notify],
  );

  const handleDeleteProfile = useCallback(
    async (profileId: string) => {
      try {
        const res = await api.deleteProfile(profileId);
        setForm(res.state);
        setAppState((prev) => (prev ? { ...prev, state: res.state, profiles: res.profiles } : prev));
        await loadInbox(undefined, res.state.profile_id);
        notify("Профиль удалён", "info");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось удалить профиль", "error");
      }
    },
    [loadInbox, notify],
  );

  const handleToggleProfile = useCallback(
    async (profileId: string, enabled: boolean) => {
      try {
        const res = await api.toggleProfile(profileId, enabled);
        setAppState((prev) => (prev ? { ...prev, profiles: res.profiles } : prev));
      } catch (err) {
        notify(err instanceof Error ? err.message : "Ошибка переключения профиля", "error");
      }
    },
    [notify],
  );

  const handleRunPipeline = useCallback(async () => {
    if (isPipelineRunning) return;
    try {
      preRunInboxCountRef.current = vacData?.new_matching_count ?? vacData?.items.length ?? 0;
      const res = await api.runPipeline({ profile_id: form?.profile_id });
      setIsPipelineRunning(true);
      setPipelineLogLine("Запускаем проверку подключённых площадок...");
      notify(res.message || "Поиск вакансий запущен", "info");
    } catch (err) {
      preRunInboxCountRef.current = null;
      notify(err instanceof Error ? err.message : "Не удалось запустить сбор", "error");
    }
  }, [isPipelineRunning, form?.profile_id, vacData?.new_matching_count, vacData?.items.length, notify]);

  const fireInboxAction = useCallback((type: "apply" | "copy_ai" | "rewrite" | "deep_check") => {
    setTriggerAction({ type, seq: Date.now() });
  }, []);

  const handleCheckUpdates = useCallback(async () => {
    if (checkingUpdates) return;
    setCheckingUpdates(true);
    try {
      const upd = await api.getUpdateStatus(true);
      setUpdateStatus(upd);
      if (upd.update_available) {
        setUpdateModalOpen(true);
      } else if (!upd.ok && upd.error) {
        notify(upd.error, "error");
      } else {
        notify(`Установлена актуальная версия v${upd.current_version}`, "success");
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : "Не удалось проверить обновления", "error");
    } finally {
      setCheckingUpdates(false);
    }
  }, [checkingUpdates, notify]);

  const handleDismissUpdate = useCallback(
    async (version: string) => {
      try {
        await api.dismissUpdate(version);
        setUpdateStatus((prev) => (prev ? { ...prev, dismissed: true } : prev));
        setUpdateModalOpen(false);
        notify(`Уведомление о v${version} скрыто до следующего релиза`, "info");
      } catch (err) {
        notify(err instanceof Error ? err.message : "Не удалось скрыть обновление", "error");
      }
    },
    [notify],
  );

  const handleApplyUpdate = useCallback(async (): Promise<boolean> => {
    const res = await api.applyUpdate();
    if (res.ok) {
      notify("Обновление запущено. Перезапускаем Отклик...", "success");
      return true;
    }
    throw new Error(res.error || "Не удалось применить обновление");
  }, [notify]);

  // Нативный десктоп UX: глушим браузерное контекстное меню вне полей ввода и выделенного текста
  useEffect(() => {
    const onContextMenu = (e: MouseEvent) => {
      if (isEditableElement(e.target)) return;
      const selection = window.getSelection()?.toString().trim();
      if (selection) return;
      e.preventDefault();
    };
    window.addEventListener("contextmenu", onContextMenu);
    return () => window.removeEventListener("contextmenu", onContextMenu);
  }, []);

  // Тихие фоновые горячие клавиши + блокировка браузерных Ctrl+S / Ctrl+P
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      const lower = e.key.toLowerCase();

      if (mod && (lower === "s" || lower === "p")) {
        e.preventDefault();
        return;
      }

      if (mod && lower === "z" && !isEditableElement(e.target)) {
        if (undoSkip || lastSkippedRef.current) {
          e.preventDefault();
          void handleUndoSkip();
        }
        return;
      }

      if (showOnboarding || section !== "inbox" || isEditableElement(e.target)) return;
      if (mod || e.altKey) return;

      if (lower === "j" || e.key === "ArrowDown") {
        if (!vacancies.length) return;
        e.preventDefault();
        const curIdx = vacancies.findIndex((v) => v.id === activeVacancy?.id);
        const next = vacancies[Math.min(vacancies.length - 1, curIdx + 1)];
        if (next) setSelectedVacId(next.id);
      } else if (lower === "k" || e.key === "ArrowUp") {
        if (!vacancies.length) return;
        e.preventDefault();
        const curIdx = vacancies.findIndex((v) => v.id === activeVacancy?.id);
        const prev = vacancies[Math.max(0, curIdx - 1)];
        if (prev) setSelectedVacId(prev.id);
      } else if (lower === "c") {
        if (!activeVacancy) return;
        e.preventDefault();
        fireInboxAction("copy_ai");
      } else if (lower === "x") {
        if (!activeVacancy) return;
        e.preventDefault();
        void handleSkipVacancy(activeVacancy);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    showOnboarding,
    section,
    vacancies,
    activeVacancy,
    undoSkip,
    handleUndoSkip,
    handleSkipVacancy,
    fireInboxAction,
  ]);

  if (initialLoading || !appState || !form) {
    return (
      <div
        className="h-screen w-screen flex items-center justify-center text-[14px]"
        style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-secondary)" }}
      >
        Загрузка Отклика...
      </div>
    );
  }

  const inboxCount = vacData?.new_matching_count ?? vacData?.items.length ?? 0;
  const applicationsCount =
    (vacData?.counts?.applied || 0) +
    (vacData?.counts?.interview || 0) +
    (vacData?.counts?.offer || 0) +
    (vacData?.counts?.rejected || 0);
  const enabledSourcesCount = Object.values(form.enabled_sources || {}).filter(Boolean).length;

  if (showOnboarding && !onboardingDismissed) {
    return (
      <>
        <OnboardingWizard
          formState={form}
          theme={theme}
          onChangeTheme={applyTheme}
          canDismiss={(vacData?.total ?? 0) > 0 || Boolean(form.api_key)}
          onDismiss={() => {
            setOnboardingDismissed(true);
            setShowOnboarding(false);
          }}
          onCompleted={async () => {
            setOnboardingDismissed(true);
            setShowOnboarding(false);
            setSection("inbox");
            await loadAppState(form.profile_id);
            await loadInbox();
          }}
          onStateReloaded={async () => {
            await loadAppState(form.profile_id);
          }}
          onNotify={notify}
        />
        {resumeRecModalOpen && (
        <ResumeRecommendationsModal
          profileId={form.profile_id}
          profileName={form.profile_name}
          existingQueries={form.queries || []}
          onAddQueryToProfile={handleAddQueryToProfile}
          onProfileUpdated={async () => {
            await loadAppState(form.profile_id);
            await loadInbox();
          }}
          onClose={() => setResumeRecModalOpen(false)}
          onNotify={notify}
        />
      )}

      {resumeScratchModalOpen && (
        <ResumeFromScratchModal
          profileId={form.profile_id}
          initialRole={form.profile_name}
          genderMode={form.gender_mode || "auto"}
          targetLanguage={form.target_language || form.language || "ru"}
          onProfileApplied={async () => {
            await loadAppState(form.profile_id);
            await loadInbox();
          }}
          onClose={() => setResumeScratchModalOpen(false)}
          onNotify={notify}
        />
      )}

      {manualImportModalOpen && (
        <LinkedInPasteModal
          profileId={form.profile_id}
          onImported={async (vacancyId) => {
            const fresh = await loadInbox();
            if (vacancyId && fresh?.items.some((v) => v.id === vacancyId)) {
              setSelectedVacId(vacancyId);
            }
          }}
          onClose={() => setManualImportModalOpen(false)}
          onNotify={notify}
        />
      )}

      {updateModalOpen && updateStatus && (
        <UpdateModal
          status={updateStatus}
          loading={checkingUpdates}
          onApply={handleApplyUpdate}
          onDismissVersion={handleDismissUpdate}
          onRefresh={handleCheckUpdates}
          onClose={() => setUpdateModalOpen(false)}
        />
      )}

      <ToastHost
          toast={toast}
          onDismissToast={() => setToast(null)}
          undoSkip={null}
          onPickSkipReason={() => {}}
          onUndoSkip={() => {}}
          onDismissUndo={() => {}}
        />
      </>
    );
  }

  return (
    <div
      className="h-screen w-screen overflow-hidden flex items-stretch justify-center p-2.5 sm:p-3"
      style={{ backgroundColor: "var(--bg-outer)", color: "var(--text-primary)" }}
    >
      <div
        className="w-full max-w-[1880px] h-full rounded-2xl border overflow-hidden flex"
        style={{
          backgroundColor: "var(--bg-canvas)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-app)",
        }}
      >
        {/* Единый неизменный левый сайдбар на всех экранах */}
        <Sidebar
          section={section}
          onSelectSection={(next) => {
            setSection(next);
            if (next === "inbox") void loadInbox();
          }}
          inboxCount={inboxCount}
          applicationsCount={applicationsCount}
          profiles={appState.profiles}
          activeProfileId={form.profile_id}
          activeProfileName={form.profile_name}
          onSwitchProfile={(pid) => void handleSwitchProfile(pid)}
          onCreateProfileQuick={() => {
            setSettingsInitialTab("profile");
            setSection("settings");
          }}
          theme={theme}
          onChangeTheme={applyTheme}
          vacancies={vacancies}
          selectedVacId={activeVacancy?.id ?? null}
          onSelectVacancy={(id) => {
            setSelectedVacId(id);
            setSection("inbox");
          }}
          loadingInbox={inboxLoading}
          filters={filters}
          onChangeFilters={(patch) => {
            setFilters((prev) => ({ ...prev, ...patch }));
            if (section !== "inbox") setSection("inbox");
          }}
          availableSources={vacData?.sources || []}
          profileMinScore={form.min_score || 65}
          onRefreshInbox={() => void loadInbox()}
          onRunPipeline={() => void handleRunPipeline()}
          isPipelineRunning={isPipelineRunning}
          pipelineLogLine={pipelineLogLine}
          schedulerInfo={vacData?.scheduler_info}
          onOpenAutopilot={() => {
            setSettingsInitialTab("autopilot");
            setSection("settings");
          }}
          currentVersion={updateStatus?.current_version || "4.3.0"}
          updateStatus={updateStatus}
          onOpenUpdateModal={() => setUpdateModalOpen(true)}
        />

        {/* Правая рабочая область текущего раздела */}
        {section === "inbox" && (
          <InboxView
            vacancies={vacancies}
            loading={inboxLoading}
            activeVacancy={activeVacancy}
            filters={filters}
            onChangeFilters={(patch) => setFilters((prev) => ({ ...prev, ...patch }))}
            profileMinScore={form.min_score || 65}
            schedulerInfo={vacData?.scheduler_info}
            enabledSourcesCount={enabledSourcesCount}
            lastCheckAt={vacData?.last_check_at}
            applicationsCount={applicationsCount}
            awaitingFollowupCount={vacData?.awaiting_followup_count ?? 0}
            borderlineCount={vacData?.borderline_count ?? 0}
            onGoApplications={(filterApplied) => {
              setAppsInitialFilter(filterApplied ? "applied" : "all");
              setSection("applications");
            }}
            onRunPipeline={() => void handleRunPipeline()}
            isPipelineRunning={isPipelineRunning}
            pipelineLogLine={pipelineLogLine}
            onVacancyUpdated={handleVacancyUpdated}
            onConfirmApplied={handleConfirmApplied}
            onSkipVacancy={handleSkipVacancy}
            onBlacklistCompany={handleBlacklistCompany}
            learningRules={appState.learning_rules}
            onDeleteLearningRule={handleDeleteLearningRule}
            onOpenManualImport={() => setManualImportModalOpen(true)}
            onRulesChanged={(rules: LearningRule[]) => {
              setAppState((prev) => (prev ? { ...prev, learning_rules: rules } : prev));
            }}
            onRulesAndExamplesUpdated={(rules: LearningRule[], examples: LetterExample[]) => {
              setAppState((prev) =>
                prev ? { ...prev, learning_rules: rules, letter_examples: examples } : prev,
              );
            }}
            onNotify={notify}
            triggerAction={triggerAction}
          />
        )}

        {section === "applications" && (
          <ApplicationsView
            profileId={form.profile_id}
            genderMode={form.gender_mode || "auto"}
            targetLanguage={form.target_language || form.language || "ru"}
            initialFilter={appsInitialFilter}
            onCountsChanged={() => {
              void loadInbox();
              void loadAppState(form.profile_id);
            }}
            onNotify={notify}
          />
        )}

        {section === "insights" && (
          <MarketInsightsView
            profileId={form.profile_id}
            profileName={form.profile_name}
            isPipelineRunning={isPipelineRunning}
            onRunPipeline={() => void handleRunPipeline()}
            onOpenResumeRecommendations={() => setResumeRecModalOpen(true)}
            onNotify={notify}
          />
        )}

        {section === "settings" && (
          <SettingsView
            initialTab={settingsInitialTab}
            appState={appState}
            form={form}
            borderlineCount={vacData?.borderline_count ?? 0}
            lastCheckAt={vacData?.last_check_at}
            onChangeForm={setForm}
            onSaveForm={handleSaveForm}
            saving={savingForm}
            onSwitchProfile={handleSwitchProfile}
            onCreateProfile={handleCreateProfile}
            onDeleteProfile={handleDeleteProfile}
            onToggleProfile={handleToggleProfile}
            onOpenOnboarding={() => {
              setOnboardingDismissed(false);
              setShowOnboarding(true);
            }}
            onOpenResumeRecommendations={() => setResumeRecModalOpen(true)}
            onOpenResumeFromScratch={() => setResumeScratchModalOpen(true)}
            onRulesChanged={(rules) =>
              setAppState((prev) => (prev ? { ...prev, learning_rules: rules } : prev))
            }
            onExamplesChanged={(examples) =>
              setAppState((prev) => (prev ? { ...prev, letter_examples: examples } : prev))
            }
            onBlacklistChanged={(bl) =>
              setForm((prev) => (prev ? { ...prev, company_blacklist: bl } : prev))
            }
            onReflectionCountChanged={(cnt) =>
              setAppState((prev) => (prev ? { ...prev, unreflected_feedback_count: cnt } : prev))
            }
            onReloadAll={async () => {
              await loadAppState(form.profile_id);
              await loadInbox();
            }}
            onRunPipeline={handleRunPipeline}
            isPipelineRunning={isPipelineRunning}
            onNotify={notify}
            profiles={appState.profiles}
            onCheckUpdates={() => void handleCheckUpdates()}
            checkingUpdates={checkingUpdates}
          />
        )}
      </div>

      {resumeRecModalOpen && (
        <ResumeRecommendationsModal
          profileId={form.profile_id}
          profileName={form.profile_name}
          existingQueries={form.queries || []}
          onAddQueryToProfile={handleAddQueryToProfile}
          onProfileUpdated={async () => {
            await loadAppState(form.profile_id);
            await loadInbox();
          }}
          onClose={() => setResumeRecModalOpen(false)}
          onNotify={notify}
        />
      )}

      {resumeScratchModalOpen && (
        <ResumeFromScratchModal
          profileId={form.profile_id}
          initialRole={form.profile_name}
          genderMode={form.gender_mode || "auto"}
          targetLanguage={form.target_language || form.language || "ru"}
          onProfileApplied={async () => {
            await loadAppState(form.profile_id);
            await loadInbox();
          }}
          onClose={() => setResumeScratchModalOpen(false)}
          onNotify={notify}
        />
      )}

      {manualImportModalOpen && (
        <LinkedInPasteModal
          profileId={form.profile_id}
          onImported={async (vacancyId) => {
            const fresh = await loadInbox();
            if (vacancyId && fresh?.items.some((v) => v.id === vacancyId)) {
              setSelectedVacId(vacancyId);
            }
          }}
          onClose={() => setManualImportModalOpen(false)}
          onNotify={notify}
        />
      )}

      {updateModalOpen && updateStatus && (
        <UpdateModal
          status={updateStatus}
          loading={checkingUpdates}
          onApply={handleApplyUpdate}
          onDismissVersion={handleDismissUpdate}
          onRefresh={handleCheckUpdates}
          onClose={() => setUpdateModalOpen(false)}
        />
      )}

      <ToastHost
        toast={toast}
        onDismissToast={() => setToast(null)}
        undoSkip={undoSkip}
        onPickSkipReason={(label, hint) => void handlePickSkipReason(label, hint)}
        onUndoSkip={() => void handleUndoSkip()}
        onDismissUndo={() => setUndoSkip(null)}
      />
    </div>
  );
};
