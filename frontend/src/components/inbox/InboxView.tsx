import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Ban,
  Brain,
  Check,
  CheckCircle2,
  ChevronDown,
  ClipboardPaste,
  Copy,
  EyeOff,
  Globe,
  Layers,
  Loader2,
  Maximize2,
  Minimize2,
  MoreHorizontal,
  RefreshCw,
  Send,
  ShieldCheck,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import { StudioResizeHandle } from "../layout/StudioResizeHandle";
import { useResizableStudio } from "../../hooks/useResizableStudio";
import type {
  DuplicateSibling,
  LearningRule,
  LearningScope,
  LetterExample,
  SchedulerInfo,
  VacancyItem,
} from "../../api/types";
import {
  buildEmployerFitItems,
  buildFitSummary,
  buildVacancyMarkdownForAi,
  cleanDisplaySalary,
  copyToClipboard,
  detectLetterPlaceholders,
  extractSummaryBullets,
  extractTimeHHMM,
  formatDescriptionBlocks,
  formatRelativeFreshness,
  formatSourceLabel,
  getMatchMeta,
  getVerdictLabel,
  normalizeLetterCompare,
  parseDeepAudit,
} from "../../utils/vacancy";
import { formatDuplicateBadgeLabel, normalizeDuplicateSiblings } from "../../utils/v4";
import type { InboxFilters } from "../layout/Sidebar";

type CentralTabId = "summary" | "description" | "company";
type StudioTabId = "letter" | "train";

interface InboxViewProps {
  vacancies: VacancyItem[];
  loading: boolean;
  activeVacancy: VacancyItem | null;
  filters: InboxFilters;
  onChangeFilters: (next: Partial<InboxFilters>) => void;
  profileMinScore: number;
  schedulerInfo?: SchedulerInfo;
  enabledSourcesCount: number;
  lastCheckAt?: string;
  applicationsCount: number;
  awaitingFollowupCount: number;
  borderlineCount: number;
  onGoApplications: (filterApplied?: boolean) => void;
  onRunPipeline: () => void;
  isPipelineRunning: boolean;
  pipelineLogLine?: string;
  onVacancyUpdated: (vac: VacancyItem) => void;
  onConfirmApplied: (vac: VacancyItem) => Promise<void>;
  onSkipVacancy: (vac: VacancyItem) => Promise<void>;
  onBlacklistCompany: (vac: VacancyItem) => Promise<void>;
  learningRules: LearningRule[];
  onDeleteLearningRule: (ruleId: number) => Promise<void>;
  onOpenManualImport: () => void;
  onRulesChanged: (rules: LearningRule[]) => void;
  onRulesAndExamplesUpdated: (rules: LearningRule[], examples: LetterExample[]) => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
  triggerAction?: { type: "apply" | "copy_ai" | "rewrite" | "deep_check"; seq: number } | null;
}

export const InboxView: React.FC<InboxViewProps> = ({
  vacancies,
  loading,
  activeVacancy,
  filters,
  onChangeFilters,
  profileMinScore,
  schedulerInfo,
  enabledSourcesCount,
  lastCheckAt,
  applicationsCount,
  awaitingFollowupCount,
  borderlineCount,
  onGoApplications,
  onRunPipeline,
  isPipelineRunning,
  pipelineLogLine,
  onVacancyUpdated,
  onConfirmApplied,
  onSkipVacancy,
  onBlacklistCompany,
  learningRules,
  onDeleteLearningRule,
  onOpenManualImport,
  onRulesChanged,
  onRulesAndExamplesUpdated,
  onNotify,
  triggerAction,
}) => {
  const [centralTab, setCentralTab] = useState<CentralTabId>("summary");
  const [studioTab, setStudioTab] = useState<StudioTabId>("letter");
  const [letterDraft, setLetterDraft] = useState("");
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved">("idle");
  const [generatingLetter, setGeneratingLetter] = useState(false);
  const [deepChecking, setDeepChecking] = useState(false);
  const [learningStyle, setLearningStyle] = useState(false);
  const [learnedLessonNote, setLearnedLessonNote] = useState("");
  const [pendingConfirmId, setPendingConfirmId] = useState<number | null>(null);
  const [guardNotice, setGuardNotice] = useState("");
  const [showChecklistDetails, setShowChecklistDetails] = useState(false);
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [dupPopoverOpen, setDupPopoverOpen] = useState(false);
  const [dupAlignRight, setDupAlignRight] = useState(false);
  const [fetchedDuplicatesMap, setFetchedDuplicatesMap] = useState<
    Record<number, { count: number; siblings: DuplicateSibling[] }>
  >({});

  // Вкладка «Пожелания для ИИ»
  const [critiqueText, setCritiqueText] = useState("");
  const [critiqueScope, setCritiqueScope] = useState<LearningScope>("all");
  const [critiqueLoading, setCritiqueLoading] = useState(false);
  const [critiqueResult, setCritiqueResult] = useState<{
    summary: string;
    added: LearningRule[];
    updated: LearningRule[];
  } | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const saveTimerRef = useRef<number | null>(null);
  const moreRef = useRef<HTMLDivElement>(null);
  const dupRef = useRef<HTMLDivElement>(null);
  const centerScrollRef = useRef<HTMLElement>(null);
  const {
    containerRef: workspaceRef,
    studioWidth,
    isDragging: isResizingStudio,
    isExpanded: isStudioExpanded,
    setExpanded: setStudioExpanded,
    toggleExpanded: toggleStudioExpanded,
    handleMouseDown: handleResizeMouseDown,
    handleDoubleClick: handleResizeDoubleClick,
  } = useResizableStudio("otklik_inbox_studio_width", 468, 380, 0.62);

  useEffect(() => {
    if (saveTimerRef.current) {
      window.clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    setLetterDraft(activeVacancy?.cover_letter ?? "");
    setSaveState("idle");
    setLearnedLessonNote("");
    setGuardNotice("");
    setShowChecklistDetails(false);
    setMoreMenuOpen(false);
    setDupPopoverOpen(false);
    setCritiqueResult(null);
    setStudioTab("letter");
    if (pendingConfirmId !== null && pendingConfirmId !== activeVacancy?.id) {
      setPendingConfirmId(null);
    }
  }, [activeVacancy?.id, activeVacancy?.cover_letter]);

  useEffect(() => {
    if (!moreMenuOpen && !dupPopoverOpen) return;
    const onDown = (e: MouseEvent) => {
      if (moreMenuOpen && moreRef.current && !moreRef.current.contains(e.target as Node)) {
        setMoreMenuOpen(false);
      }
      if (dupPopoverOpen && dupRef.current && !dupRef.current.contains(e.target as Node)) {
        setDupPopoverOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setMoreMenuOpen(false);
        setDupPopoverOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [moreMenuOpen, dupPopoverOpen]);

  // Если у вакансии пришёл duplicate_count >= 2 без inline duplicate_siblings, тихо догружаем из /api/v4/duplicates
  useEffect(() => {
    if (!activeVacancy) return;
    const count = activeVacancy.duplicate_count ?? 0;
    const hasInline = Array.isArray(activeVacancy.duplicate_siblings) && activeVacancy.duplicate_siblings.length > 0;
    if (count < 2 || hasInline || fetchedDuplicatesMap[activeVacancy.id]) return;

    let cancelled = false;
    api
      .getVacancyDuplicates(activeVacancy.id, activeVacancy.profile_id)
      .then((res) => {
        if (cancelled) return;
        setFetchedDuplicatesMap((prev) => ({
          ...prev,
          [activeVacancy.id]: {
            count: res.duplicate_count,
            siblings: normalizeDuplicateSiblings(res.duplicate_siblings, activeVacancy),
          },
        }));
      })
      .catch(() => {
        // Если /api/v4/duplicates недоступен, оставляем без бейджа
      });

    return () => {
      cancelled = true;
    };
  }, [activeVacancy, fetchedDuplicatesMap]);

  const audit = useMemo(
    () => (activeVacancy ? parseDeepAudit(activeVacancy.deep_audit_json) : null),
    [activeVacancy],
  );
  const fit = useMemo(
    () => (activeVacancy ? buildFitSummary(activeVacancy, audit) : { pros: [], cautions: [], checklist: [] }),
    [activeVacancy, audit],
  );
  const employerFitItems = useMemo(() => buildEmployerFitItems(audit), [audit]);
  const summaryData = useMemo(
    () => (activeVacancy ? extractSummaryBullets(activeVacancy, audit) : { intro: "", bullets: [], extraNote: "" }),
    [activeVacancy, audit],
  );
  const descriptionBlocks = useMemo(
    () => (activeVacancy ? formatDescriptionBlocks(activeVacancy.description) : []),
    [activeVacancy],
  );

  const duplicateSiblings = useMemo(() => {
    if (!activeVacancy) return [];
    const inline = normalizeDuplicateSiblings(activeVacancy.duplicate_siblings, activeVacancy);
    if (inline.length > 0) return inline;
    return fetchedDuplicatesMap[activeVacancy.id]?.siblings ?? [];
  }, [activeVacancy, fetchedDuplicatesMap]);

  const effectiveDuplicateCount = useMemo(() => {
    if (!activeVacancy) return 0;
    return Math.max(
      activeVacancy.duplicate_count ?? 0,
      fetchedDuplicatesMap[activeVacancy.id]?.count ?? 0,
      duplicateSiblings.length > 0 ? duplicateSiblings.length + 1 : 0,
    );
  }, [activeVacancy, fetchedDuplicatesMap, duplicateSiblings.length]);

  const placeholders = useMemo(() => detectLetterPlaceholders(letterDraft), [letterDraft]);
  const backendWarnings = activeVacancy?.letter_warnings ?? [];
  const allWarnings = useMemo(() => {
    const out: string[] = [];
    const seen = new Set<string>();
    for (const w of backendWarnings) {
      const k = w.toLowerCase();
      if (!seen.has(k)) {
        seen.add(k);
        out.push(w);
      }
    }
    for (const ph of placeholders) {
      const msg = `Незаполненная заглушка: ${ph.token}`;
      if (!out.some((x) => x.includes(ph.token))) {
        out.push(msg);
      }
    }
    return out;
  }, [backendWarnings, placeholders]);

  const isLetterEdited = useMemo(() => {
    if (!activeVacancy) return false;
    const draftNorm = normalizeLetterCompare(letterDraft);
    if (!draftNorm || draftNorm.length < 30) return false;
    const origNorm = normalizeLetterCompare(activeVacancy.original_cover_letter);
    if (!origNorm) return false;
    return draftNorm !== origNorm;
  }, [activeVacancy, letterDraft]);

  const persistLetterNow = async (vac: VacancyItem, text: string) => {
    setSaveState("saving");
    try {
      const res = await api.saveLetter({
        id: vac.id,
        url: vac.url,
        cover_letter: text,
        allow_empty: true,
        silent: true,
      });
      if (res.vacancy) onVacancyUpdated(res.vacancy);
      setSaveState("saved");
    } catch {
      setSaveState("idle");
    }
  };

  const handleLetterChange = (value: string) => {
    setLetterDraft(value);
    setGuardNotice("");
    setSaveState("idle");
    if (!activeVacancy) return;
    if (saveTimerRef.current) window.clearTimeout(saveTimerRef.current);
    const targetVac = activeVacancy;
    saveTimerRef.current = window.setTimeout(() => {
      void persistLetterNow(targetVac, value);
    }, 650);
  };

  const handleCopyAi = async () => {
    if (!activeVacancy) return;
    const md = buildVacancyMarkdownForAi(activeVacancy, audit, letterDraft);
    const ok = await copyToClipboard(md);
    onNotify(ok ? "Разбор вакансии скопирован для ИИ" : "Не удалось скопировать", ok ? "success" : "error");
  };

  const handleCopyLetter = async () => {
    const clean = letterDraft.trim();
    if (!clean) {
      onNotify("Текст письма пуст", "info");
      return;
    }
    const ok = await copyToClipboard(clean);
    onNotify(ok ? "Письмо скопировано в буфер" : "Не удалось скопировать письмо", ok ? "success" : "error");
  };

  const handleGenerateLetter = async (regenerate: boolean) => {
    if (!activeVacancy || generatingLetter) return;
    setGeneratingLetter(true);
    try {
      const res = await api.generateLetter({
        id: activeVacancy.id,
        url: activeVacancy.url,
        regenerate,
      });
      if (res.vacancy) {
        onVacancyUpdated(res.vacancy);
        setLetterDraft(res.vacancy.cover_letter || res.cover_letter || "");
      }
      onNotify(regenerate ? "Письмо переписано" : "Письмо подготовлено", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка генерации письма", "error");
    } finally {
      setGeneratingLetter(false);
    }
  };

  const handleDeepCheck = async () => {
    if (!activeVacancy || deepChecking) return;
    setDeepChecking(true);
    try {
      const res = await api.deepCheck({ id: activeVacancy.id, url: activeVacancy.url });
      if (res.vacancy) onVacancyUpdated(res.vacancy);
      onNotify("Глубокая проверка компании обновлена", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка проверки компании", "error");
    } finally {
      setDeepChecking(false);
    }
  };

  const handleLearnStyle = async () => {
    if (!activeVacancy || learningStyle) return;
    const text = letterDraft.trim();
    if (!text) return;
    setLearningStyle(true);
    try {
      await persistLetterNow(activeVacancy, text);
      const res = await api.learnFromLetter({
        id: activeVacancy.id,
        url: activeVacancy.url,
        golden_letter: text,
      });
      onRulesAndExamplesUpdated(res.rules || [], res.letter_examples || []);
      if (res.vacancy) onVacancyUpdated(res.vacancy);
      const lesson = res.learned_summary || "Стиль письма сохранён в эталоны";
      setLearnedLessonNote(lesson);
      onNotify(`Стиль запомнен: ${lesson}`, "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось запомнить стиль", "error");
    } finally {
      setLearningStyle(false);
    }
  };

  const handleIngestCritique = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeVacancy) return;
    const text = critiqueText.trim();
    if (!text || critiqueLoading) return;
    setCritiqueLoading(true);
    setCritiqueResult(null);
    try {
      const res = await api.ingestCritique({
        critique_text: text,
        profile_id: activeVacancy.profile_id,
        vacancy_id: activeVacancy.id,
        scope: critiqueScope,
      });
      onRulesChanged(res.rules || []);
      setCritiqueResult({
        summary: res.summary || "Разбор сохранён в память ИИ",
        added: res.rules_added || [],
        updated: res.rules_updated || [],
      });
      setCritiqueText("");
      onNotify("Правила усвоены в память ИИ", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось разобрать правило", "error");
    } finally {
      setCritiqueLoading(false);
    }
  };

  const focusFirstPlaceholder = () => {
    if (!placeholders.length || !textareaRef.current) return;
    const first = placeholders[0];
    textareaRef.current.focus();
    textareaRef.current.setSelectionRange(first.index, first.index + first.length);
  };

  const handlePrimaryApply = async (bypassGuard = false) => {
    if (!activeVacancy) return;
    const hasTest = Boolean(activeVacancy.has_test);
    const hasDraft = letterDraft.trim().length > 0;

    if (!bypassGuard && hasDraft && (placeholders.length > 0 || backendWarnings.length > 0)) {
      if (placeholders.length > 0) {
        setGuardNotice(
          `В письме осталась незаполненная заглушка ${placeholders[0].token}. Заполните её или откройте вакансию как есть.`,
        );
        focusFirstPlaceholder();
      } else {
        setGuardNotice(`Проверьте предупреждение перед отправкой: ${backendWarnings[0]}`);
      }
      return;
    }

    setGuardNotice("");
    if (hasDraft) {
      await copyToClipboard(letterDraft.trim());
    }
    if (activeVacancy.url) {
      window.open(activeVacancy.url, "_blank", "noopener,noreferrer");
    }
    setPendingConfirmId(activeVacancy.id);
    onNotify(
      hasTest && !hasDraft
        ? "Анкета открыта в новой вкладке"
        : hasDraft
          ? "Письмо скопировано, вакансия открыта"
          : "Вакансия открыта в новой вкладке",
      "info",
    );
  };

  // Реакция на тихие фоновые горячие клавиши
  useEffect(() => {
    if (!triggerAction || !activeVacancy) return;
    if (triggerAction.type === "copy_ai") void handleCopyAi();
    if (triggerAction.type === "apply") void handlePrimaryApply(false);
    if (triggerAction.type === "rewrite") void handleGenerateLetter(true);
    if (triggerAction.type === "deep_check") void handleDeepCheck();
  }, [triggerAction?.seq]);

  const isFilteredEmpty =
    !loading &&
    vacancies.length === 0 &&
    (Boolean(filters.q.trim()) ||
      filters.source !== "all" ||
      filters.includeBorderline ||
      filters.minScore > profileMinScore);

  const isEmptyQueue = !loading && vacancies.length === 0;

  // Пустое состояние очереди (сайдбар остаётся на месте!)
  if (isEmptyQueue) {
    const lastCheckHHMM = extractTimeHHMM(lastCheckAt);
    const nextCheckHHMM = extractTimeHHMM(schedulerInfo?.next_run);

    return (
      <main
        data-testid="inbox-zero"
        className="flex-1 min-w-0 h-full overflow-y-auto flex items-center justify-center px-10 py-10"
        style={{ backgroundColor: "var(--bg-canvas)" }}
      >
        <div className="max-w-[740px] w-full flex flex-col items-center text-center">
          <div
            className="w-22 h-22 rounded-full flex items-center justify-center mb-6"
            style={{
              backgroundColor: "var(--status-high-bg)",
              boxShadow: "0 0 0 12px color-mix(in srgb, var(--status-high-solid) 10%, transparent)",
            }}
          >
            <div
              className="w-16 h-16 rounded-full flex items-center justify-center text-white"
              style={{ backgroundColor: "var(--status-high-solid)" }}
            >
              <Check size={34} strokeWidth={2.5} />
            </div>
          </div>

          <h1
            className="text-[32px] font-bold tracking-[-0.025em] leading-tight"
            style={{ color: "var(--text-primary)" }}
          >
            {isFilteredEmpty ? "По выбранным фильтрам вакансий нет" : "Все новые вакансии разобраны"}
          </h1>

          <p className="mt-3 text-[15.5px] leading-relaxed max-w-[560px]" style={{ color: "var(--text-secondary)" }}>
            {isFilteredEmpty ? (
              "Попробуйте ослабить порог совпадения или сбросить выбранные фильтры в левой панели."
            ) : (
              <>
                Радар проверил {enabledSourcesCount || 10} площадок
                {lastCheckHHMM ? ` в ${lastCheckHHMM}` : ""}.{" "}
                {schedulerInfo?.configured && nextCheckHHMM
                  ? `Следующая автоматическая проверка запустится в ${nextCheckHHMM}.`
                  : "Новые подходящие позиции появятся здесь после следующего запуска."}
              </>
            )}
          </p>

          {/* 3 плитки живой статистики из БД */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4 w-full mt-9">
            <button
              type="button"
              onClick={() => onGoApplications(false)}
              className="rounded-2xl border p-5 text-left transition-colors hover:border-[var(--border-strong)]"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-studio)",
              }}
            >
              <div className="flex items-center justify-between gap-2 text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
                <span>Откликов отправлено</span>
                <Send size={16} strokeWidth={1.75} style={{ color: "var(--text-muted)" }} />
              </div>
              <div className="mt-3 text-[32px] font-bold tabular-nums leading-none" style={{ color: "var(--text-primary)" }}>
                {applicationsCount}
              </div>
            </button>

            <button
              type="button"
              onClick={() => onGoApplications(true)}
              className="rounded-2xl border p-5 text-left transition-colors hover:border-[var(--border-strong)]"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-studio)",
              }}
            >
              <div className="flex items-center justify-between gap-2 text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
                <span>Ждут напоминания HR</span>
                <AlertTriangle size={16} strokeWidth={1.75} style={{ color: awaitingFollowupCount > 0 ? "var(--status-mid)" : "var(--text-muted)" }} />
              </div>
              <div className="mt-3 text-[32px] font-bold tabular-nums leading-none" style={{ color: "var(--text-primary)" }}>
                {awaitingFollowupCount}
              </div>
            </button>

            <button
              type="button"
              onClick={() =>
                onChangeFilters({
                  q: "",
                  source: "all",
                  includeBorderline: true,
                  minScore: Math.min(35, profileMinScore),
                })
              }
              className="rounded-2xl border p-5 text-left transition-colors hover:border-[var(--border-strong)]"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-studio)",
              }}
            >
              <div className="flex items-center justify-between gap-2 text-[13px] whitespace-nowrap" style={{ color: "var(--text-secondary)" }}>
                <span>Пограничных (35-64%)</span>
                <EyeOff size={16} strokeWidth={1.75} className="shrink-0" style={{ color: "var(--text-muted)" }} />
              </div>
              <div className="mt-3 text-[32px] font-bold tabular-nums leading-none" style={{ color: "var(--text-primary)" }}>
                {borderlineCount}
              </div>
            </button>
          </div>

          {isPipelineRunning && pipelineLogLine && (
            <div
              className="mt-5 w-full rounded-xl border px-4 py-3 text-[13.5px] flex items-center justify-center gap-2"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
            >
              <Loader2 size={15} strokeWidth={2} className="animate-spin shrink-0" />
              <span className="truncate">{pipelineLogLine}</span>
            </div>
          )}

          <div className="mt-8 flex flex-wrap items-center justify-center gap-3.5">
            {isFilteredEmpty ? (
              <button
                type="button"
                onClick={() =>
                  onChangeFilters({
                    q: "",
                    minScore: profileMinScore,
                    source: "all",
                    includeBorderline: false,
                    sort: "urgent",
                  })
                }
                className="btn-primary h-12 px-6 rounded-xl text-[15px] font-semibold inline-flex items-center gap-2"
              >
                <span>Сбросить фильтры</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={onRunPipeline}
                disabled={isPipelineRunning}
                className="btn-primary h-12 px-6 rounded-xl text-[15px] font-semibold inline-flex items-center gap-2"
              >
                {isPipelineRunning ? <Loader2 size={16} strokeWidth={2} className="animate-spin" /> : null}
                <span>{isPipelineRunning ? "Проверяем площадки..." : "Проверить новые вакансии сейчас"}</span>
                {!isPipelineRunning && <ArrowRight size={17} strokeWidth={2} />}
              </button>
            )}

            <button
              type="button"
              data-testid="inbox-zero-manual-import"
              onClick={onOpenManualImport}
              className="btn-outline h-12 px-5 rounded-xl text-[15px] font-medium inline-flex items-center gap-2"
            >
              <ClipboardPaste size={16} strokeWidth={1.9} />
              <span>Добавить вакансию вручную</span>
            </button>

            <button
              type="button"
              data-testid="inbox-zero-show-borderline"
              onClick={() =>
                onChangeFilters({
                  q: "",
                  source: "all",
                  includeBorderline: true,
                  minScore: Math.min(35, profileMinScore),
                })
              }
              className="btn-outline h-12 px-5 rounded-xl text-[15px] font-medium inline-flex items-center gap-1.5"
            >
              <span>Посмотреть пограничные вакансии ({borderlineCount})</span>
            </button>
          </div>
        </div>
      </main>
    );
  }

  if (!activeVacancy) {
    return (
      <main
        className="flex-1 min-w-0 h-full flex items-center justify-center text-[15px]"
        style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-muted)" }}
      >
        {loading ? "Загрузка вакансий..." : "Выберите вакансию слева"}
      </main>
    );
  }

  const activeMatch = getMatchMeta(activeVacancy.score);
  const activeFresh = formatRelativeFreshness(activeVacancy);
  const activeSalary = cleanDisplaySalary(activeVacancy.salary);
  const activeVerdict = getVerdictLabel(audit?.verdict || activeVacancy.audit_verdict, audit?.verdict_label);
  const emp = audit?.employer_info;
  const hasTest = Boolean(activeVacancy.has_test);
  const isConfirming = pendingConfirmId === activeVacancy.id;
  const handleToggleDupPopover = () => {
    if (!dupPopoverOpen && dupRef.current && centerScrollRef.current) {
      const btnRect = dupRef.current.getBoundingClientRect();
      const mainRect = centerScrollRef.current.getBoundingClientRect();
      setDupAlignRight(btnRect.left + 324 > mainRect.right - 12);
    }
    setDupPopoverOpen((v) => !v);
  };

  const isVerifiedCompany = emp?.trusted === true || activeVerdict?.tone === "high";
  const hasSavedAudit = Boolean(
    audit && (audit.employer_summary || audit.honest_fit?.length || audit.questions_for_hr?.length),
  );

  const matchPillStyle =
    activeMatch.tone === "high" || activeMatch.tone === "good"
      ? {
          backgroundColor: "var(--status-high-bg)",
          color: "var(--status-high)",
          borderColor: "var(--status-high-border)",
        }
      : {
          backgroundColor: "var(--status-mid-bg)",
          color: "var(--status-mid)",
          borderColor: "var(--status-mid-border)",
        };

  return (
    <div
      ref={workspaceRef}
      data-testid="inbox-workspace"
      className="flex-1 min-w-0 h-full flex overflow-hidden"
      style={{ backgroundColor: "var(--bg-canvas)" }}
    >
      {/* Центральный лист вакансии: занимает всю ширину minmax(0, 1fr) с явно видимым 8px скроллбаром */}
      {!isStudioExpanded && (
      <main
        ref={centerScrollRef}
        data-testid="inbox-center-scroll"
        className="flex-1 min-w-0 h-full overflow-y-auto visible-scroll px-9 py-5"
      >
        <div className="w-full space-y-4.5 pb-6">
          {/* 1. Единая чистая верхняя строка: метаданные слева + тихие действия справа */}
          <div className="flex items-center justify-between gap-4 text-[13.5px]">
            <div
              className="flex items-center gap-2 min-w-0 overflow-hidden whitespace-nowrap"
              style={{ color: "var(--text-secondary)" }}
            >
              <span className="font-medium truncate" style={{ color: "var(--text-primary)" }}>
                {activeVacancy.company || "Компания не указана"}
              </span>
              {isVerifiedCompany && (
                <>
                  <span style={{ color: "var(--text-muted)" }}>·</span>
                  <span
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[12.5px] font-medium shrink-0"
                    style={{
                      backgroundColor: "var(--status-high-bg)",
                      color: "var(--status-high)",
                    }}
                  >
                    <span>Проверено</span>
                    <Check size={13} strokeWidth={2.4} />
                  </span>
                </>
              )}
              {activeVacancy.source && (
                <>
                  <span style={{ color: "var(--text-muted)" }}>·</span>
                  <span className="shrink-0">{formatSourceLabel(activeVacancy.source)}</span>
                </>
              )}
              {activeVacancy.location && activeVacancy.location !== "Не указан" && (
                <>
                  <span style={{ color: "var(--text-muted)" }}>·</span>
                  <span className="truncate">{activeVacancy.location}</span>
                </>
              )}
              {activeFresh.text && (
                <>
                  <span style={{ color: "var(--text-muted)" }}>·</span>
                  <span className="shrink-0" title={activeFresh.title}>
                    {activeFresh.text}
                  </span>
                </>
              )}
            </div>

            <div className="flex items-center gap-2.5 shrink-0 text-[13px] font-medium whitespace-nowrap">
              <button
                type="button"
                data-testid="btn-manual-import-vacancy"
                onClick={onOpenManualImport}
                className="btn-outline h-8 px-2.5 rounded-lg inline-flex items-center gap-1.5 text-[12.5px] font-medium"
                style={{ color: "var(--text-secondary)" }}
                title="Вставить вакансию с LinkedIn или другого сайта вручную"
              >
                <ClipboardPaste size={13.5} strokeWidth={1.9} />
                <span>Добавить вручную</span>
              </button>

              {activeVacancy.url && (
                <a
                  href={activeVacancy.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 transition-colors hover:underline text-[13.5px]"
                  style={{ color: "var(--accent-soft-text)" }}
                >
                  <span>Открыть вакансию</span>
                  <ArrowUpRight size={15} strokeWidth={2} />
                </a>
              )}

              <div className="relative" ref={moreRef}>
                <button
                  type="button"
                  data-testid="btn-more-menu"
                  onClick={() => setMoreMenuOpen((v) => !v)}
                  className="h-8 px-2.5 rounded-lg border inline-flex items-center gap-1 text-[13px] font-medium transition-colors"
                  style={{
                    backgroundColor: moreMenuOpen ? "var(--bg-subtle)" : "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--text-secondary)",
                  }}
                >
                  <span>Ещё</span>
                  <MoreHorizontal size={15} strokeWidth={1.9} />
                </button>

                {moreMenuOpen && (
                  <div
                    data-testid="inbox-more-popover"
                    className="absolute right-0 mt-1.5 w-[332px] whitespace-normal rounded-xl border p-1.5 z-40 animate-fade-up space-y-0.5"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      boxShadow: "var(--shadow-popover)",
                    }}
                  >
                    <button
                      type="button"
                      data-testid="btn-blacklist-company"
                      onClick={() => {
                        setMoreMenuOpen(false);
                        void onBlacklistCompany(activeVacancy);
                      }}
                      className="w-full px-3 py-2.5 rounded-lg text-left text-[13.5px] font-medium flex items-center gap-2.5 transition-colors hover:bg-[var(--bg-subtle)]"
                      style={{ color: "var(--status-danger)" }}
                    >
                      <Ban size={15} strokeWidth={1.9} className="shrink-0" />
                      <span>Скрыть компанию навсегда</span>
                    </button>

                    <button
                      type="button"
                      data-testid="btn-copy-ai"
                      onClick={() => {
                        setMoreMenuOpen(false);
                        void handleCopyAi();
                      }}
                      className="w-full px-3 py-2.5 rounded-lg text-left text-[13.5px] font-medium flex items-center gap-2.5 transition-colors hover:bg-[var(--bg-subtle)]"
                      style={{ color: "var(--text-primary)" }}
                    >
                      <Copy size={15} strokeWidth={1.9} className="shrink-0" style={{ color: "var(--text-secondary)" }} />
                      <span>Скопировать разбор вакансии (Markdown)</span>
                    </button>
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* 2. Крупный коммерческий заголовок */}
          <h1
            className="text-[30px] xl:text-[32px] font-bold tracking-[-0.025em] leading-[1.18]"
            style={{ color: "var(--text-primary)" }}
          >
            {activeVacancy.title}
          </h1>

          {/* 3. Плашка главных условий */}
          <div
            className="inline-flex flex-wrap items-center gap-x-3.5 gap-y-2 px-4.5 py-2.5 rounded-xl border text-[14px] overflow-visible"
            style={{
              backgroundColor: "var(--bg-conditions)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <span className="text-[17px] font-semibold tabular-nums" style={{ color: "var(--text-primary)" }}>
              {activeSalary || "Зарплата по договоренности"}
            </span>
            {activeVacancy.location && activeVacancy.location !== "Не указан" && (
              <>
                <span style={{ color: "var(--text-muted)" }}>·</span>
                <span className="text-[14px]" style={{ color: "var(--text-secondary)" }}>
                  {activeVacancy.location}
                </span>
              </>
            )}
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span
              className="inline-flex items-center px-2.5 py-0.5 rounded-lg border text-[14px] font-semibold tabular-nums"
              style={matchPillStyle}
            >
              {activeMatch.label}
            </span>
            {hasTest && (
              <span
                className="inline-flex items-center px-2.5 py-0.5 rounded-lg border text-[13.5px] font-medium"
                style={{
                  backgroundColor: "var(--status-mid-bg)",
                  borderColor: "var(--status-mid-border)",
                  color: "var(--status-mid)",
                }}
              >
                Есть анкета на сайте
              </span>
            )}
            {effectiveDuplicateCount >= 2 && duplicateSiblings.length > 0 && (
              <div className="relative inline-flex" ref={dupRef}>
                <button
                  type="button"
                  data-testid="btn-duplicates-badge"
                  onClick={handleToggleDupPopover}
                  className="h-7 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1.5 whitespace-nowrap transition-opacity hover:opacity-90"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    borderColor: "var(--accent-soft-border)",
                    color: "var(--accent-soft-text)",
                  }}
                >
                  <Layers size={13} strokeWidth={2} className="shrink-0" />
                  <span>{formatDuplicateBadgeLabel(duplicateSiblings.length)}</span>
                  <ChevronDown
                    size={12.5}
                    strokeWidth={2.1}
                    className={`shrink-0 transition-transform ${dupPopoverOpen ? "rotate-180" : ""}`}
                  />
                </button>

                {dupPopoverOpen && (
                  <div
                    data-testid="duplicates-popover"
                    className={`absolute top-full mt-2 ${dupAlignRight ? "right-0" : "left-0"} w-[312px] max-h-[260px] overflow-y-auto visible-scroll rounded-xl border divide-y z-40 animate-fade-up`}
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      boxShadow: "var(--shadow-popover)",
                    }}
                  >
                    <div
                      className="px-3.5 py-2.5 text-[12.5px] font-semibold"
                      style={{ color: "var(--text-secondary)", borderColor: "var(--border-hairline)" }}
                    >
                      Копии этой вакансии на других сайтах
                    </div>
                    {duplicateSiblings.map((sib, idx) => (
                      <div
                        key={`${sib.source}-${sib.url}-${idx}`}
                        className="px-3.5 py-2.5 flex items-center justify-between gap-3"
                        style={{ borderColor: "var(--border-hairline)" }}
                      >
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div
                            className="text-[13.5px] font-semibold truncate"
                            style={{ color: "var(--text-primary)" }}
                          >
                            {formatSourceLabel(sib.source) || "Другая площадка"}
                          </div>
                          <div
                            className="text-[12.5px] truncate tabular-nums"
                            style={{ color: "var(--text-secondary)" }}
                          >
                            {sib.salary || "Зарплата не указана"}
                          </div>
                        </div>

                        {sib.url && (
                          <a
                            href={sib.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            onClick={() => setDupPopoverOpen(false)}
                            className="inline-flex items-center gap-1 text-[12.5px] font-semibold whitespace-nowrap hover:underline shrink-0"
                            style={{ color: "var(--accent-soft-text)" }}
                          >
                            <span>Открыть там</span>
                            <ArrowUpRight size={13} strokeWidth={2.1} />
                          </a>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 4. Две просторные смысловые карточки с деликатным цветовым кодированием */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <section
              className="rounded-2xl border p-4 space-y-2.5"
              style={{
                backgroundColor: "var(--card-pro-bg)",
                borderColor: "var(--card-pro-border)",
                boxShadow: "var(--shadow-card)",
              }}
            >
              <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Почему вам подходит
              </h2>
              {fit.pros.length > 0 ? (
                <ul className="space-y-2">
                  {fit.pros.map((item, idx) => (
                    <li key={idx} className="flex items-start gap-2.5 text-[14px] leading-[1.5]">
                      <CheckCircle2
                        size={16}
                        strokeWidth={2}
                        className="shrink-0 mt-[3px]"
                        style={{ color: "var(--status-high)" }}
                      />
                      <span style={{ color: "var(--text-primary)" }}>{item}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-[14px]" style={{ color: "var(--text-muted)" }}>
                  Совпадение по ключевым навыкам и формату вашего профиля.
                </p>
              )}
            </section>

            <section
              className="rounded-2xl border p-4 space-y-2.5"
              style={{
                backgroundColor: "var(--card-caution-bg)",
                borderColor: "var(--card-caution-border)",
                boxShadow: "var(--shadow-card)",
              }}
            >
              <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                На что обратить внимание
              </h2>
              {fit.cautions.length > 0 ? (
                <ul className="space-y-2">
                  {fit.cautions.map((item, idx) => (
                    <li key={idx} className="flex items-start gap-2.5 text-[14px] leading-[1.5]">
                      <AlertTriangle
                        size={16}
                        strokeWidth={2}
                        className="shrink-0 mt-[3px]"
                        style={{ color: "var(--status-mid)" }}
                      />
                      <span style={{ color: "var(--text-primary)" }}>{item}</span>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-[14px]" style={{ color: "var(--text-muted)" }}>
                  Явных стоп-факторов и рисков по тексту вакансии не обнаружено.
                </p>
              )}
            </section>
          </div>

          {/* 5. 3 чистые русские вкладки внутри центрального листа (БЕЗ overflow-x-auto и без микро-скроллов!) */}
          <div className="pt-1 overflow-visible">
            <div
              className="border-b flex items-center flex-wrap gap-7 overflow-visible"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              {(
                [
                  { id: "summary" as const, label: "Кратко о вакансии" },
                  { id: "description" as const, label: "Полное описание" },
                  { id: "company" as const, label: "О работодателе" },
                ] as const
              ).map((tab) => {
                const active = centralTab === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    data-inbox-tab={tab.id}
                    onClick={() => setCentralTab(tab.id)}
                    className="relative pb-3 pt-1 text-[15px] whitespace-nowrap transition-colors"
                    style={{
                      color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                      fontWeight: active ? 600 : 500,
                    }}
                  >
                    <span>{tab.label}</span>
                    {active && (
                      <span
                        className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full"
                        style={{ backgroundColor: "var(--accent-primary)" }}
                      />
                    )}
                  </button>
                );
              })}
            </div>

            <div className="pt-4">
              {/* Вкладка 1: Кратко о вакансии */}
              {centralTab === "summary" && (
                <div className="space-y-4">
                  {summaryData.intro && (
                    <p className="text-[15px] leading-[1.6]" style={{ color: "var(--text-primary)" }}>
                      {summaryData.intro}
                    </p>
                  )}

                  {summaryData.bullets.length > 0 && (
                    <ul className="space-y-3">
                      {summaryData.bullets.map((b, i) => (
                        <li
                          key={i}
                          className="flex items-start gap-3 text-[14.5px] xl:text-[15px] leading-[1.58]"
                          style={{ color: "var(--text-primary)" }}
                        >
                          <span
                            className="w-1.5 h-1.5 rounded-full shrink-0 mt-[10px]"
                            style={{ backgroundColor: "var(--text-secondary)" }}
                          />
                          <span>{b}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              {/* Вкладка 2: Полное описание */}
              {centralTab === "description" && (
                <div className="space-y-4">
                  {activeVacancy.contacts && (
                    <div
                      className="rounded-xl border px-4 py-3 text-[14px]"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                        Контакты из вакансии:{" "}
                      </span>
                      <span style={{ color: "var(--text-secondary)" }}>{activeVacancy.contacts}</span>
                    </div>
                  )}

                  {descriptionBlocks.length === 0 ? (
                    <p className="text-[15px]" style={{ color: "var(--text-muted)" }}>
                      Полное описание вакансии отсутствует.
                    </p>
                  ) : (
                    <div
                      className="space-y-3.5 text-[14.5px] xl:text-[15px] leading-[1.65]"
                      style={{ color: "var(--text-primary)" }}
                    >
                      {descriptionBlocks.map((block, idx) => {
                        if (block.type === "heading") {
                          return (
                            <h3
                              key={idx}
                              className="text-[15.5px] font-semibold pt-2"
                              style={{ color: "var(--text-primary)" }}
                            >
                              {block.text}
                            </h3>
                          );
                        }
                        if (block.type === "list" && block.items) {
                          return (
                            <ul key={idx} className="space-y-2.5 pl-1">
                              {block.items.map((item, j) => (
                                <li key={j} className="flex items-start gap-3">
                                  <span
                                    className="w-1.5 h-1.5 rounded-full shrink-0 mt-[10px]"
                                    style={{ backgroundColor: "var(--text-muted)" }}
                                  />
                                  <span>{item}</span>
                                </li>
                              ))}
                            </ul>
                          );
                        }
                        return <p key={idx}>{block.text}</p>;
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* Вкладка 3: О работодателе (единый чистый дизайн-код белых карточек divide-y) */}
              {centralTab === "company" && (
                <div className="space-y-4" data-testid="inbox-company-panel">
                  {/* Карточка 1: Досье работодателя */}
                  <section
                    className="rounded-2xl border divide-y overflow-hidden"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      boxShadow: "var(--shadow-card)",
                    }}
                  >
                    <div
                      className="px-5 py-4 flex flex-wrap items-center justify-between gap-3"
                      style={{ borderColor: "var(--border-hairline)" }}
                    >
                      <div className="space-y-1.5 min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[16px] font-semibold" style={{ color: "var(--text-primary)" }}>
                            {activeVacancy.company || "Компания не указана"}
                          </span>
                          {activeVacancy.source && (
                            <span
                              className="px-2 py-0.5 rounded-md text-[12px] font-medium"
                              style={{
                                backgroundColor: "var(--bg-subtle)",
                                color: "var(--text-secondary)",
                              }}
                            >
                              {formatSourceLabel(activeVacancy.source)}
                            </span>
                          )}
                          {emp?.trusted === true && (
                            <span
                              className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md text-[12px] font-medium"
                              style={{
                                backgroundColor: "var(--status-high-bg)",
                                color: "var(--status-high)",
                              }}
                            >
                              <span>Подтверждён на площадке</span>
                              <Check size={12.5} strokeWidth={2.4} />
                            </span>
                          )}
                          {emp?.accredited_it && (
                            <span
                              className="px-2.5 py-0.5 rounded-md text-[12px] font-medium"
                              style={{
                                backgroundColor: "var(--accent-soft)",
                                color: "var(--accent-soft-text)",
                              }}
                            >
                              ИТ-аккредитация
                            </span>
                          )}
                          {activeVerdict && (
                            <span
                              className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-md text-[12px] font-medium border"
                              style={{
                                backgroundColor:
                                  activeVerdict.tone === "high"
                                    ? "var(--status-high-bg)"
                                    : activeVerdict.tone === "mid"
                                      ? "var(--status-mid-bg)"
                                      : "var(--status-danger-bg)",
                                borderColor:
                                  activeVerdict.tone === "high"
                                    ? "var(--status-high-border)"
                                    : activeVerdict.tone === "mid"
                                      ? "var(--status-mid-border)"
                                      : "var(--status-danger-border)",
                                color:
                                  activeVerdict.tone === "high"
                                    ? "var(--status-high)"
                                    : activeVerdict.tone === "mid"
                                      ? "var(--status-mid)"
                                      : "var(--status-danger)",
                              }}
                            >
                              <ShieldCheck size={12.5} strokeWidth={2} />
                              <span>{activeVerdict.text}</span>
                            </span>
                          )}
                        </div>

                        <div
                          className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px]"
                          style={{ color: "var(--text-secondary)" }}
                        >
                          {emp?.rating !== undefined && emp.rating !== "" && (
                            <span className="font-medium tabular-nums" style={{ color: "var(--text-primary)" }}>
                              Рейтинг: {emp.rating}
                              {typeof emp.reviews_count === "number" ? ` (${emp.reviews_count} отзывов)` : ""}
                            </span>
                          )}
                          {typeof emp?.open_vacancies === "number" && (
                            <span>Открытых вакансий: {emp.open_vacancies}</span>
                          )}
                          {emp?.area && <span>· {emp.area}</span>}
                          {emp?.industries && emp.industries.length > 0 && (
                            <span>· {emp.industries.slice(0, 2).join(", ")}</span>
                          )}
                          {emp?.site_url && (
                            <a
                              href={emp.site_url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 font-medium hover:underline"
                              style={{ color: "var(--accent-soft-text)" }}
                            >
                              <Globe size={13} strokeWidth={1.85} />
                              <span>Сайт компании</span>
                            </a>
                          )}
                        </div>
                      </div>

                      <button
                        type="button"
                        data-testid="btn-deep-check"
                        onClick={() => void handleDeepCheck()}
                        disabled={deepChecking}
                        className="btn-outline h-8.5 px-3.5 rounded-lg text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
                      >
                        {deepChecking ? (
                          <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                        ) : (
                          <RefreshCw size={14} strokeWidth={1.85} />
                        )}
                        <span>
                          {deepChecking
                            ? "Загружаю..."
                            : hasSavedAudit
                              ? "Обновить сведения"
                              : "Догрузить сведения"}
                        </span>
                      </button>
                    </div>

                    <div className="px-5 py-3.5 space-y-1.5 text-[14px] leading-[1.58]" style={{ borderColor: "var(--border-hairline)" }}>
                      {audit?.employer_summary && (
                        <p style={{ color: "var(--text-primary)" }}>{audit.employer_summary}</p>
                      )}
                      {audit?.reality_check &&
                        audit.reality_check.trim() !== audit.employer_summary?.trim() && (
                          <p style={{ color: audit?.employer_summary ? "var(--text-secondary)" : "var(--text-primary)" }}>
                            {audit.reality_check}
                          </p>
                        )}
                      {!audit?.employer_summary && !audit?.reality_check && (
                        <p style={{ color: "var(--text-muted)" }}>
                          Подробные сведения о работодателе ещё не загружены. Нажмите «Догрузить сведения» справа.
                        </p>
                      )}
                    </div>
                  </section>

                  {/* Ниже 2 чистые белые карточки: Соответствие опыту + Что спросить на собеседовании */}
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
                    <section
                      className="rounded-2xl border overflow-hidden"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        boxShadow: "var(--shadow-card)",
                      }}
                    >
                      <div
                        className="px-5 py-3 border-b"
                        style={{ borderColor: "var(--border-hairline)" }}
                      >
                        <h3 className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                          Соответствие опыту
                        </h3>
                      </div>
                      <div className="px-5 py-3.5">
                        {employerFitItems.length > 0 ? (
                          <ul className="space-y-2.5">
                            {employerFitItems.map((item, idx) => (
                              <li
                                key={idx}
                                className="flex items-start gap-2.5 text-[13.5px] leading-[1.5]"
                                style={{ color: "var(--text-primary)" }}
                              >
                                {item.kind === "match" ? (
                                  <Check
                                    size={15.5}
                                    strokeWidth={2.3}
                                    className="shrink-0 mt-[3px]"
                                    style={{ color: "var(--status-high)" }}
                                  />
                                ) : (
                                  <AlertCircle
                                    size={15.5}
                                    strokeWidth={2}
                                    className="shrink-0 mt-[3px]"
                                    style={{ color: "var(--status-mid)" }}
                                  />
                                )}
                                <span>{item.text}</span>
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p className="text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                            Нажмите «Догрузить сведения», чтобы сравнить требования вакансии с вашим опытом.
                          </p>
                        )}
                      </div>
                    </section>

                    <section
                      className="rounded-2xl border overflow-hidden"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        boxShadow: "var(--shadow-card)",
                      }}
                    >
                      <div
                        className="px-5 py-3 border-b flex items-center justify-between gap-2"
                        style={{ borderColor: "var(--border-hairline)" }}
                      >
                        <h3 className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                          Что спросить на собеседовании
                        </h3>
                        {audit?.questions_for_hr && audit.questions_for_hr.length > 0 && (
                          <button
                            type="button"
                            onClick={async () => {
                              const txt = audit.questions_for_hr!
                                .map((q, idx) => `${idx + 1}. ${q}`)
                                .join("\n");
                              const ok = await copyToClipboard(txt);
                              onNotify(
                                ok ? "Вопросы скопированы" : "Ошибка копирования",
                                ok ? "success" : "error",
                              );
                            }}
                            className="inline-flex items-center gap-1 text-[12.5px] font-medium hover:underline shrink-0"
                            style={{ color: "var(--accent-soft-text)" }}
                          >
                            <Copy size={13} strokeWidth={1.9} />
                            <span>Скопировать</span>
                          </button>
                        )}
                      </div>
                      <div className="px-5 py-3.5">
                        {audit?.questions_for_hr && audit.questions_for_hr.length > 0 ? (
                          <ol
                            className="space-y-2.5 text-[13.5px] leading-[1.52]"
                            style={{ color: "var(--text-primary)" }}
                          >
                            {audit.questions_for_hr.slice(0, 3).map((q, idx) => (
                              <li key={idx} className="flex items-start gap-2.5">
                                <span
                                  className="font-semibold tabular-nums shrink-0"
                                  style={{ color: "var(--text-muted)" }}
                                >
                                  {idx + 1}.
                                </span>
                                <span>{q}</span>
                              </li>
                            ))}
                          </ol>
                        ) : (
                          <p className="text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                            Практичные вопросы появятся после загрузки сведений о работодателе.
                          </p>
                        )}
                      </div>
                    </section>
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>
      </main>
      )}

      {!isStudioExpanded && (
        <StudioResizeHandle
          isDragging={isResizingStudio}
          onMouseDown={handleResizeMouseDown}
          onDoubleClick={handleResizeDoubleClick}
          testId="inbox-studio-resize-handle"
        />
      )}

      {/* Правая плавающая карточка-студия: вся работа ИИ (Письмо отклика | Пожелания для ИИ) */}
      <aside
        data-testid="letter-studio"
        className={`${
          isStudioExpanded
            ? "flex-1 min-w-0 my-4 mx-5"
            : "shrink-0 my-5 mr-5 ml-1"
        } rounded-2xl border p-5 flex flex-col gap-3.5 min-h-0`}
        style={{
          ...(isStudioExpanded ? {} : { width: `${studioWidth}px` }),
          backgroundColor: "var(--bg-studio)",
          borderColor: "var(--border-studio)",
          boxShadow: "var(--shadow-studio)",
        }}
      >
        {isStudioExpanded && (
          <div
            className="flex items-center justify-between gap-3 pb-2.5 border-b shrink-0"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <div className="flex items-center gap-3 min-w-0 flex-1">
              <button
                type="button"
                data-testid="btn-back-to-inbox-vacancy"
                onClick={() => setStudioExpanded(false)}
                className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0"
              >
                <ArrowLeft size={14} strokeWidth={2} />
                <span>К вакансии</span>
              </button>
              <div className="min-w-0 flex-1">
                <div className="text-[14px] font-bold truncate" style={{ color: "var(--text-primary)" }}>
                  {activeVacancy.title}
                </div>
                <div className="text-[12px] truncate" style={{ color: "var(--text-muted)" }}>
                  {activeVacancy.company || "Компания не указана"}
                </div>
              </div>
            </div>
            <button
              type="button"
              data-testid="btn-toggle-inbox-studio-expand"
              onClick={toggleStudioExpanded}
              title="Свернуть панель"
              aria-label="Свернуть панель"
              className="btn-outline h-8.5 w-8.5 rounded-xl inline-flex items-center justify-center shrink-0"
            >
              <Minimize2 size={14.5} strokeWidth={2} />
            </button>
          </div>
        )}

        {/* Сегментированный переключатель в едином стиле с «Моими откликами» */}
        <div className="flex items-center gap-2 shrink-0">
          <div
            className="flex-1 min-w-0 grid grid-cols-2 gap-1 p-1 rounded-xl border"
            style={{
              backgroundColor: "var(--bg-subtle)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <button
              type="button"
              data-studio-tab="letter"
              onClick={() => setStudioTab("letter")}
              className="h-8.5 rounded-lg text-[13.5px] font-medium transition-all"
              style={
                studioTab === "letter"
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              Письмо отклика
            </button>
            <button
              type="button"
              data-studio-tab="train"
              onClick={() => setStudioTab("train")}
              className="h-8.5 rounded-lg text-[13.5px] font-medium transition-all inline-flex items-center justify-center gap-1.5"
              style={
                studioTab === "train"
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              <Brain size={13.5} strokeWidth={1.9} />
              <span>Пожелания для ИИ</span>
            </button>
          </div>
          {!isStudioExpanded && (
            <button
              type="button"
              data-testid="btn-toggle-inbox-studio-expand"
              onClick={toggleStudioExpanded}
              title="Развернуть панель"
              aria-label="Развернуть панель"
              className="btn-outline h-10 w-10 rounded-xl inline-flex items-center justify-center shrink-0"
              style={{ color: "var(--text-secondary)" }}
            >
              <Maximize2 size={14.5} strokeWidth={2} />
            </button>
          )}
        </div>

        {/* Режим 1: Письмо отклика */}
        {studioTab === "letter" && (
          <>
            <div className="flex items-center justify-between gap-2 shrink-0">
              <span className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                {saveState === "saving"
                  ? "Сохраняю черновик..."
                  : saveState === "saved"
                    ? "Правки сохранены"
                    : "Черновик письма"}
              </span>

              <div className="flex items-center gap-3 shrink-0 flex-wrap justify-end">
                <button
                  type="button"
                  data-testid="btn-rewrite-letter"
                  onClick={() => void handleGenerateLetter(true)}
                  disabled={generatingLetter}
                  className="text-[13px] font-medium transition-colors hover:underline inline-flex items-center gap-1"
                  style={{ color: "var(--text-secondary)" }}
                >
                  {generatingLetter && <Loader2 size={13} strokeWidth={2} className="animate-spin" />}
                  <span>Переписать</span>
                </button>

                {isLetterEdited && (
                  <button
                    type="button"
                    data-testid="btn-learn-style"
                    onClick={() => void handleLearnStyle()}
                    disabled={learningStyle}
                    className="px-2.5 py-1 rounded-lg border text-[12px] font-semibold transition-colors inline-flex items-center gap-1"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--accent-soft-border)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                    }}
                  >
                    {learningStyle && <Loader2 size={12} strokeWidth={2} className="animate-spin" />}
                    <span>Запомнить мой стиль</span>
                  </button>
                )}

                <button
                  type="button"
                  data-testid="btn-copy-letter"
                  onClick={() => void handleCopyLetter()}
                  className="text-[13px] font-medium transition-colors hover:underline"
                  style={{ color: "var(--text-secondary)" }}
                >
                  Скопировать
                </button>
              </div>
            </div>

            {learnedLessonNote && (
              <div
                className="rounded-xl border px-3.5 py-2 text-[12.5px] font-medium shrink-0"
                style={{
                  backgroundColor: "var(--status-high-bg)",
                  borderColor: "var(--status-high-border)",
                  color: "var(--status-high)",
                }}
              >
                Выучено: {learnedLessonNote}
              </div>
            )}

            {/* Белый/графитовый внутренний лист письма с аккуратными углами без серой полосы трека */}
            <div
              className="letter-sheet flex-1 min-h-[140px] rounded-xl border flex flex-col relative overflow-hidden"
              style={{
                backgroundColor: "var(--bg-letter)",
                borderColor: "var(--border-hairline)",
              }}
            >
              {hasTest && !letterDraft.trim() ? (
                <div className="flex-1 flex flex-col items-center justify-center p-6 text-center space-y-3.5">
                  <p className="text-[14.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                    На площадке для этой вакансии открывается анкета работодателя, поэтому письмо не генерировалось автоматически.
                  </p>
                  <button
                    type="button"
                    onClick={() => void handleGenerateLetter(false)}
                    disabled={generatingLetter}
                    className="btn-outline h-9.5 px-4 rounded-xl text-[13.5px] font-medium inline-flex items-center gap-2"
                  >
                    {generatingLetter && <Loader2 size={14} strokeWidth={2} className="animate-spin" />}
                    <span>Сгенерировать письмо вручную</span>
                  </button>
                </div>
              ) : (
                <textarea
                  ref={textareaRef}
                  data-testid="letter-textarea"
                  value={letterDraft}
                  onChange={(e) => handleLetterChange(e.target.value)}
                  placeholder="Сопроводительное письмо появится здесь..."
                  className="flex-1 w-full px-5 py-4 bg-transparent text-[14.5px] xl:text-[15px] leading-[1.64] resize-none border-0 outline-none"
                  style={{ color: "var(--text-primary)" }}
                />
              )}
            </div>

            {/* Плашка чек-листа и валидатора */}
            {guardNotice ? (
              <div
                className="rounded-xl border px-4 py-3 text-[13px] space-y-2 shrink-0"
                style={{
                  backgroundColor: "var(--status-mid-bg)",
                  borderColor: "var(--status-mid-border)",
                  color: "var(--status-mid)",
                }}
              >
                <div className="flex items-start gap-2 font-medium">
                  <AlertTriangle size={15.5} strokeWidth={2} className="shrink-0 mt-0.5" />
                  <span>{guardNotice}</span>
                </div>
                <div className="flex items-center justify-end gap-3.5">
                  <button
                    type="button"
                    onClick={() => setGuardNotice("")}
                    className="text-[12.5px] font-medium hover:underline"
                    style={{ color: "var(--text-secondary)" }}
                  >
                    Исправлю
                  </button>
                  <button
                    type="button"
                    onClick={() => void handlePrimaryApply(true)}
                    className="text-[12.5px] font-semibold underline"
                    style={{ color: "var(--status-mid)" }}
                  >
                    Всё равно открыть
                  </button>
                </div>
              </div>
            ) : allWarnings.length > 0 ? (
              <div
                className="rounded-xl border px-4 py-2.5 text-[13px] space-y-1 shrink-0 max-h-[148px] overflow-y-auto"
                style={{
                  backgroundColor: "var(--status-mid-bg)",
                  borderColor: "var(--status-mid-border)",
                  color: "var(--status-mid)",
                }}
              >
                <div className="flex items-center gap-2 font-semibold">
                  <AlertTriangle size={14.5} strokeWidth={2} className="shrink-0" />
                  <span>Проверьте перед отправкой</span>
                </div>
                <ul className="space-y-0.5 pl-5 list-disc text-[12.5px]" style={{ color: "var(--text-primary)" }}>
                  {allWarnings.slice(0, 3).map((w, i) => (
                    <li key={i}>{w}</li>
                  ))}
                </ul>
              </div>
            ) : fit.checklist.length > 0 ? (
              <div
                className="rounded-xl border px-4 py-2.5 text-[13px] shrink-0 space-y-2"
                style={{
                  backgroundColor: "var(--status-high-bg)",
                  borderColor: "var(--status-high-border)",
                  color: "var(--status-high)",
                }}
              >
                <button
                  type="button"
                  onClick={() => setShowChecklistDetails((v) => !v)}
                  className="w-full flex items-center justify-between gap-2 text-left font-medium"
                >
                  <span className="inline-flex items-center gap-2">
                    <CheckCircle2 size={15.5} strokeWidth={2.1} className="shrink-0" />
                    <span>Чек-лист работодателя учтён</span>
                  </span>
                  <span className="text-[12px] opacity-80">{showChecklistDetails ? "Скрыть" : "Показать"}</span>
                </button>
                {showChecklistDetails && (
                  <ul className="space-y-1 pl-6 list-disc text-[12.5px]" style={{ color: "var(--text-primary)" }}>
                    {fit.checklist.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                )}
              </div>
            ) : letterDraft.trim() ? (
              <div
                className="rounded-xl border px-4 py-2.5 text-[13px] font-medium flex items-center gap-2 shrink-0"
                style={{
                  backgroundColor: "var(--status-high-bg)",
                  borderColor: "var(--status-high-border)",
                  color: "var(--status-high)",
                }}
              >
                <CheckCircle2 size={15.5} strokeWidth={2.1} className="shrink-0" />
                <span>Письмо проверено и готово к отклику</span>
              </div>
            ) : null}
          </>
        )}

        {/* Режим 2: Пожелания для ИИ прямо в правой студии (вакансия слева остаётся перед глазами!) */}
        {studioTab === "train" && (
          <div
            data-testid="inbox-train-panel"
            className="flex-1 min-h-0 rounded-xl border p-4 flex flex-col gap-3 overflow-hidden"
            style={{
              backgroundColor: "var(--bg-letter)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <form onSubmit={handleIngestCritique} className="flex flex-col gap-2.5 shrink-0">
              <div className="space-y-0.5">
                <div className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Подскажите ИИ, что учесть на будущее
                </div>
                <p className="text-[12.5px] leading-snug" style={{ color: "var(--text-secondary)" }}>
                  Напишите своими словами, что учитывать в оценке или письмах
                </p>
              </div>

              {/* Аккуратные пилюли выбора области */}
              <div className="flex flex-wrap items-center gap-1.5">
                {(
                  [
                    { id: "all" as const, label: "Весь поиск" },
                    { id: "scoring" as const, label: "Оценка вакансий" },
                    { id: "letter" as const, label: "Стиль писем" },
                  ] as const
                ).map((opt) => {
                  const active = critiqueScope === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => setCritiqueScope(opt.id)}
                      className="h-7 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                      style={{
                        backgroundColor: active ? "var(--accent-soft)" : "var(--bg-canvas)",
                        borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                        color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                      }}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>

              <textarea
                rows={4}
                value={critiqueText}
                onChange={(e) => setCritiqueText(e.target.value)}
                placeholder="Например: не предлагать вакансии с обязательным офисом / в письмах делать акцент на реальных задачах..."
                className="w-full rounded-xl border p-3 text-[13.5px] leading-[1.52] resize-none outline-none"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }}
              />

              <button
                type="submit"
                data-testid="btn-ingest-critique"
                disabled={!critiqueText.trim() || critiqueLoading}
                className="btn-primary w-full h-9.5 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center justify-center gap-2"
              >
                {critiqueLoading ? (
                  <Loader2 size={14.5} strokeWidth={2} className="animate-spin" />
                ) : (
                  <Brain size={14.5} strokeWidth={1.9} />
                )}
                <span>{critiqueLoading ? "Запоминаю..." : "Запомнить правило"}</span>
              </button>

              {critiqueResult && (
                <div
                  className="rounded-xl border px-3 py-2 space-y-1 text-[12.5px]"
                  style={{
                    backgroundColor: "var(--status-high-bg)",
                    borderColor: "var(--status-high-border)",
                    color: "var(--status-high)",
                  }}
                >
                  <div className="font-semibold">{critiqueResult.summary}</div>
                  {critiqueResult.added.length > 0 && (
                    <ul className="space-y-0.5 text-[12px]" style={{ color: "var(--text-primary)" }}>
                      {critiqueResult.added.map((r) => (
                        <li key={r.id}>+ {r.rule_text}</li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </form>

            {/* Список уже активных правил из памяти ИИ с крестиком удаления */}
            <div
              className="pt-2.5 border-t flex-1 min-h-0 flex flex-col gap-1.5 overflow-hidden"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div className="flex items-center justify-between gap-2 shrink-0">
                <span className="text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                  Активные правила в памяти ИИ ({learningRules.filter((r) => r.enabled).length})
                </span>
              </div>

              <div
                data-testid="inbox-active-rules-list"
                className="flex-1 min-h-0 overflow-y-auto visible-scroll space-y-1.5 pr-0.5"
              >
                {learningRules.filter((r) => r.enabled).length === 0 ? (
                  <div className="text-[12.5px] py-2" style={{ color: "var(--text-muted)" }}>
                    Активных правил пока нет. Добавьте первое пожелание выше.
                  </div>
                ) : (
                  learningRules
                    .filter((r) => r.enabled)
                    .map((rule) => (
                      <div
                        key={rule.id}
                        data-active-rule-id={rule.id}
                        className="rounded-lg border px-2.5 py-2 flex items-start justify-between gap-2 text-[12.5px] leading-snug"
                        style={{
                          backgroundColor: "var(--bg-surface)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-primary)",
                        }}
                      >
                        <span className="flex-1 min-w-0 break-words">
                          {String(rule.rule_text || "").replace(/[\u2013\u2014]/g, "-")}
                        </span>
                        <button
                          type="button"
                          data-testid={`btn-delete-active-rule-${rule.id}`}
                          onClick={() => void onDeleteLearningRule(rule.id)}
                          className="p-0.5 rounded opacity-60 hover:opacity-100 shrink-0 mt-0.5"
                          style={{ color: "var(--text-muted)" }}
                          title="Удалить правило"
                          aria-label="Удалить правило"
                        >
                          <X size={13} strokeWidth={2.1} />
                        </button>
                      </div>
                    ))
                )}
              </div>
            </div>
          </div>
        )}

        {/* Нижние крупные кнопки h-12 (48px) */}
        {isConfirming ? (
          <div
            data-testid="inline-apply-confirm"
            className="pt-2.5 border-t space-y-3 shrink-0 animate-fade-up"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <div className="text-[14.5px] font-semibold text-center" style={{ color: "var(--text-primary)" }}>
              Вы открыли вакансию. Отклик отправлен?
            </div>
            <div className="grid grid-cols-2 gap-3">
              <button
                type="button"
                data-testid="btn-confirm-applied"
                onClick={() => {
                  setPendingConfirmId(null);
                  void onConfirmApplied(activeVacancy);
                }}
                className="h-12 px-4 rounded-xl text-[14.5px] font-semibold text-white transition-opacity hover:opacity-92"
                style={{ backgroundColor: "var(--status-high-solid)" }}
              >
                Да, в мои отклики
              </button>
              <button
                type="button"
                data-testid="btn-confirm-skip"
                onClick={() => {
                  setPendingConfirmId(null);
                  void onSkipVacancy(activeVacancy);
                }}
                className="btn-secondary-soft h-12 px-4 rounded-xl text-[14.5px] font-semibold"
              >
                Нет, пропустить
              </button>
            </div>
            <button
              type="button"
              onClick={() => setPendingConfirmId(null)}
              className="w-full text-center text-[13px] font-medium hover:underline"
              style={{ color: "var(--text-muted)" }}
            >
              Оставить во входящих
            </button>
          </div>
        ) : (
          <div className="space-y-2.5 shrink-0 pt-0.5">
            <button
              type="button"
              data-testid="btn-primary-apply"
              onClick={() => void handlePrimaryApply(false)}
              className="btn-primary w-full h-12 px-5 rounded-xl text-[15px] font-semibold inline-flex items-center justify-center gap-2"
            >
              <span>
                {hasTest && !letterDraft.trim() ? "Открыть анкету на сайте" : "Скопировать письмо и открыть"}
              </span>
              <ArrowUpRight size={17} strokeWidth={2.2} />
            </button>

            <button
              type="button"
              data-testid="btn-skip-vacancy"
              onClick={() => void onSkipVacancy(activeVacancy)}
              className="btn-secondary-soft w-full h-12 px-5 rounded-xl text-[15px] font-semibold"
            >
              Не подходит
            </button>
          </div>
        )}
      </aside>
    </div>
  );
};
