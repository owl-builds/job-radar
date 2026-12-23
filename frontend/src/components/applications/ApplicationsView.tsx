import React, { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  Bell,
  Check,
  ChevronDown,
  Copy,
  GraduationCap,
  Loader2,
  Maximize2,
  Minimize2,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  GenderMode,
  InterviewPrepData,
  TargetLanguage,
  UserVacancyStatus,
  VacancyItem,
} from "../../api/types";
import { InterviewSimulatorPanel } from "./InterviewSimulatorPanel";
import { StudioResizeHandle } from "../layout/StudioResizeHandle";
import { useResizableStudio } from "../../hooks/useResizableStudio";
import {
  buildVacancyMarkdownForAi,
  cleanDisplaySalary,
  copyToClipboard,
  formatDaysAgoRu,
  formatSourceLabel,
  getCompanyInitials,
  getDaysSince,
  parseDeepAudit,
  pluralDaysRu,
} from "../../utils/vacancy";
import { formatInterviewPrepForCopy, parseInterviewPrep } from "../../utils/v4";

export type AppsFilterPill = "all" | "applied" | "interview" | "offer" | "rejected" | "skipped";

interface ApplicationsViewProps {
  profileId?: string;
  genderMode?: GenderMode;
  targetLanguage?: TargetLanguage;
  initialFilter?: AppsFilterPill;
  onCountsChanged: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const STATUS_OPTIONS: { value: UserVacancyStatus; label: string }[] = [
  { value: "applied", label: "Жду ответ" },
  { value: "interview", label: "Собеседование / Тест" },
  { value: "offer", label: "Оффер" },
  { value: "rejected", label: "Отказ" },
];

function getStatusPillColors(status: UserVacancyStatus): { bg: string; color: string; border: string } {
  if (status === "interview") {
    return {
      bg: "var(--accent-soft)",
      color: "var(--accent-soft-text)",
      border: "var(--accent-soft-border)",
    };
  }
  if (status === "offer") {
    return {
      bg: "var(--status-high-bg)",
      color: "var(--status-high)",
      border: "var(--status-high-border)",
    };
  }
  if (status === "rejected") {
    return {
      bg: "var(--status-danger-bg)",
      color: "var(--status-danger)",
      border: "var(--status-danger-border)",
    };
  }
  return {
    bg: "var(--bg-subtle)",
    color: "var(--text-primary)",
    border: "var(--border-hairline)",
  };
}

export const ApplicationsView: React.FC<ApplicationsViewProps> = ({
  profileId,
  genderMode = "auto",
  targetLanguage = "ru",
  initialFilter = "all",
  onCountsChanged,
  onNotify,
}) => {
  const [filterPill, setFilterPill] = useState<AppsFilterPill>(initialFilter);
  const [search, setSearch] = useState("");
  const [items, setItems] = useState<VacancyItem[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [previewTab, setPreviewTab] = useState<"letter" | "followup" | "interview">("letter");

  // Кэш напоминаний HR по ID вакансии
  const [followupMap, setFollowupMap] = useState<Record<number, string>>({});
  const [followupLoadingId, setFollowupLoadingId] = useState<number | null>(null);
  const [followupError, setFollowupError] = useState("");

  // Кэш шпаргалок «К собеседованию» по ID вакансии
  const [interviewMode, setInterviewMode] = useState<"prep" | "simulator">("prep");
  const [interviewPrepMap, setInterviewPrepMap] = useState<Record<number, InterviewPrepData>>({});
  const [interviewSubTab, setInterviewSubTab] = useState<"qa" | "gaps">("qa");
  const [interviewLoadingId, setInterviewLoadingId] = useState<number | null>(null);
  const [interviewError, setInterviewError] = useState("");
  const {
    containerRef: studioContainerRef,
    studioWidth,
    isDragging: isResizingStudio,
    isExpanded: isStudioExpanded,
    setExpanded: setStudioExpanded,
    toggleExpanded: toggleStudioExpanded,
    handleMouseDown: handleResizeMouseDown,
    handleDoubleClick: handleResizeDoubleClick,
  } = useResizableStudio("otklik_apps_studio_width", 468, 380, 0.62);

  useEffect(() => {
    setFilterPill(initialFilter);
  }, [initialFilter]);

  const loadList = async () => {
    setLoading(true);
    try {
      const userStatusParam =
        filterPill === "skipped"
          ? "irrelevant"
          : filterPill === "all"
            ? "applied,interview,offer,rejected"
            : filterPill;
      const res = await api.getVacancies({
        user_status: userStatusParam,
        q: search.trim() || undefined,
        sort: "newest",
        profile_id: profileId,
        limit: 300,
      });
      const fetched = [...(res.items || [])].sort((a, b) => {
        const ta = new Date(a.applied_at || a.updated_at || a.created_at || 0).getTime();
        const tb = new Date(b.applied_at || b.updated_at || b.created_at || 0).getTime();
        return tb - ta;
      });
      setItems(fetched);
      setCounts(res.counts || {});
      setSelectedId((cur) => {
        if (cur && fetched.some((it) => it.id === cur)) return cur;
        return fetched[0]?.id ?? null;
      });
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось загрузить отклики", "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    const t = window.setTimeout(() => {
      void loadList();
    }, search ? 200 : 0);
    return () => window.clearTimeout(t);
  }, [filterPill, search, profileId]);

  const sortedItems = useMemo(() => {
    return [...items].sort((a, b) => {
      const ta = new Date(a.applied_at || a.updated_at || a.created_at || 0).getTime();
      const tb = new Date(b.applied_at || b.updated_at || b.created_at || 0).getTime();
      return tb - ta;
    });
  }, [items]);

  const selectedVac = useMemo(
    () => sortedItems.find((v) => v.id === selectedId) || sortedItems[0] || null,
    [sortedItems, selectedId],
  );

  // Шаблон по умолчанию для выбранного отклика, пока ИИ-напоминание не сгенерировано
  const defaultFollowupTemplate = useMemo(() => {
    if (!selectedVac) return "";
    return `Добрый день! Пишу напомнить о своём отклике на вакансию ${selectedVac.title}. Если удалось ознакомиться с резюме, с интересом жду обратной связи. Спасибо!`;
  }, [selectedVac]);

  const currentFollowupText = selectedVac
    ? (followupMap[selectedVac.id] ?? defaultFollowupTemplate)
    : "";

  const currentInterviewPrep = useMemo<InterviewPrepData | null>(() => {
    if (!selectedVac) return null;
    if (interviewPrepMap[selectedVac.id]) return interviewPrepMap[selectedVac.id];
    return parseInterviewPrep(selectedVac.interview_prep);
  }, [selectedVac, interviewPrepMap]);

  const handleCopySummary = async (vac: VacancyItem | null = selectedVac) => {
    if (!vac) return;
    const md = buildVacancyMarkdownForAi(
      vac,
      parseDeepAudit(vac.deep_audit_json),
      vac.cover_letter || "",
    );
    const ok = await copyToClipboard(md);
    onNotify(ok ? "Сводка скопирована" : "Ошибка копирования", ok ? "success" : "error");
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.tagName === "SELECT" ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.key.toLowerCase() === "c" && selectedVac) {
        e.preventDefault();
        void handleCopySummary(selectedVac);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedVac]);

  const handleGenerateInterviewPrep = async (vac: VacancyItem, force = false) => {
    setSelectedId(vac.id);
    setPreviewTab("interview");
    setInterviewError("");
    setInterviewLoadingId(vac.id);
    try {
      const res = await api.generateInterviewPrep({
        vacancy_id: vac.id,
        profile_id: profileId,
        force,
        regenerate: force,
      });
      setInterviewPrepMap((prev) => ({ ...prev, [vac.id]: res.prep }));
      if (res.vacancy) {
        setItems((prev) => prev.map((it) => (it.id === vac.id ? res.vacancy! : it)));
      }
      onNotify(force ? "Разбор к собеседованию обновлён" : "Шпаргалка к собеседованию готова", "success");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось подготовить разбор к собеседованию";
      setInterviewError(msg);
      onNotify(msg, "error");
    } finally {
      setInterviewLoadingId(null);
    }
  };

  const handleStatusChange = async (vac: VacancyItem, nextStatus: UserVacancyStatus) => {
    if (vac.user_status === nextStatus) return;
    setItems((prev) => prev.map((it) => (it.id === vac.id ? { ...it, user_status: nextStatus } : it)));
    try {
      const res = await api.updateFeedback({
        id: vac.id,
        url: vac.url,
        user_status: nextStatus,
      });
      if (res.vacancy) {
        setItems((prev) => prev.map((it) => (it.id === vac.id ? res.vacancy : it)));
      }
      if (res.counts) setCounts(res.counts);
      onCountsChanged();
      const label = STATUS_OPTIONS.find((o) => o.value === nextStatus)?.label || nextStatus;
      onNotify(`Статус обновлён: ${label}`, "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось обновить статус", "error");
      void loadList();
    }
  };

  const handleRestoreToInbox = async (vac: VacancyItem) => {
    setItems((prev) => prev.filter((it) => it.id !== vac.id));
    try {
      await api.updateFeedback({ id: vac.id, url: vac.url, user_status: "new" });
      onCountsChanged();
      onNotify("Вакансия возвращена во Входящие", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка возврата во Входящие", "error");
      void loadList();
    }
  };

  const handleGenerateFollowup = async (vac: VacancyItem) => {
    setSelectedId(vac.id);
    setPreviewTab("followup");
    setFollowupError("");
    setFollowupLoadingId(vac.id);
    try {
      const res = await api.generateFollowup({ id: vac.id, url: vac.url });
      if (res.followup_text) {
        setFollowupMap((prev) => ({ ...prev, [vac.id]: res.followup_text }));
        onNotify("Текст напоминания подготовлен", "success");
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось сгенерировать напоминание";
      setFollowupError(msg);
      onNotify(msg, "error");
    } finally {
      setFollowupLoadingId(null);
    }
  };

  const sentTotal =
    (counts.applied || 0) + (counts.interview || 0) + (counts.offer || 0) + (counts.rejected || 0);
  const skippedTotal = counts.irrelevant || 0;

  const pills: { id: AppsFilterPill; label: string; count: number | null }[] = [
    { id: "all", label: "Все", count: sentTotal },
    { id: "applied", label: "Жду ответ", count: counts.applied || 0 },
    { id: "interview", label: "Собеседование / Тест", count: counts.interview || 0 },
    { id: "offer", label: "Оффер", count: counts.offer || 0 },
    { id: "rejected", label: "Отказ", count: counts.rejected || 0 },
    { id: "skipped", label: "Пропущенные", count: skippedTotal },
  ];

  const selectedRefDate = selectedVac ? selectedVac.applied_at || selectedVac.updated_at || selectedVac.created_at : null;
  const selectedDays = getDaysSince(selectedRefDate);
  const selectedStatusLabel =
    selectedVac?.user_status === "irrelevant"
      ? "Пропущена"
      : STATUS_OPTIONS.find((o) => o.value === selectedVac?.user_status)?.label || "Жду ответ";

  return (
    <div
      data-testid="applications-view"
      className="flex-1 min-w-0 h-full flex flex-col overflow-hidden"
      style={{ backgroundColor: "var(--bg-canvas)" }}
    >
      {/* Шапка раздела */}
      {!isStudioExpanded && (
      <header
        className="px-10 pt-7 pb-5 border-b shrink-0 space-y-4"
        style={{ borderColor: "var(--border-hairline)" }}
      >
        <div className="flex items-baseline gap-3">
          <h1 className="text-[30px] font-bold tracking-[-0.025em]" style={{ color: "var(--text-primary)" }}>
            Мои отклики
          </h1>
          <span className="text-[26px] font-medium tabular-nums" style={{ color: "var(--text-muted)" }}>
            {sentTotal}
          </span>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            {pills.map((pill) => {
              const active = filterPill === pill.id;
              return (
                <button
                  key={pill.id}
                  type="button"
                  data-apps-filter={pill.id}
                  onClick={() => setFilterPill(pill.id)}
                  className="h-10 px-4.5 rounded-full border text-[14px] font-medium inline-flex items-center gap-2 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--pill-dark-bg)" : "var(--bg-surface)",
                    borderColor: active ? "var(--pill-dark-bg)" : "var(--border-hairline)",
                    color: active ? "var(--pill-dark-fg)" : "var(--text-primary)",
                  }}
                >
                  <span>{pill.label}</span>
                  {pill.count !== null && (
                    <span
                      className="tabular-nums text-[13.5px]"
                      style={{ color: active ? "var(--pill-dark-fg)" : "var(--text-muted)", opacity: active ? 0.8 : 1 }}
                    >
                      {pill.count}
                    </span>
                  )}
                </button>
              );
            })}
          </div>

          <div
            className="h-10 w-80 max-w-full px-3.5 rounded-xl border flex items-center gap-2"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <Search size={16} strokeWidth={1.85} style={{ color: "var(--text-muted)" }} />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Поиск по компании, роли..."
              className="flex-1 min-w-0 bg-transparent text-[14px] outline-none"
            />
            {search && (
              <button
                type="button"
                onClick={() => setSearch("")}
                style={{ color: "var(--text-muted)" }}
                aria-label="Очистить поиск"
              >
                <X size={15} strokeWidth={1.9} />
              </button>
            )}
          </div>
        </div>
      </header>
      )}

      {/* Основная 2-колоночная область: список откликов + правая карточка предпросмотра */}
      <div ref={studioContainerRef} className="flex-1 min-h-0 flex overflow-hidden">
        {/* Список вакансий с явно видимым 8px скроллбаром */}
        {!isStudioExpanded && (
        <div
          data-testid="applications-list-scroll"
          className="flex-1 min-w-0 h-full overflow-y-auto visible-scroll divide-y"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          {loading ? (
            <div className="py-16 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
              Загружаю историю откликов...
            </div>
          ) : sortedItems.length === 0 ? (
            <div className="py-20 px-8 text-center space-y-2">
              <p className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                {filterPill === "skipped" ? "Пропущенных вакансий пока нет" : "В этой категории откликов пока нет"}
              </p>
              <p className="text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                {filterPill === "skipped"
                  ? "Скрытые вакансии появляются здесь, и любую можно вернуть во Входящие."
                  : "Отправляйте отклики из раздела Входящие, чтобы отслеживать ответы и напоминать HR."}
              </p>
            </div>
          ) : (
            sortedItems.map((vac) => {
              const selected = selectedVac?.id === vac.id;
              const sal = cleanDisplaySalary(vac.salary);
              const refDate = vac.applied_at || vac.updated_at || vac.created_at;
              const days = getDaysSince(refDate);
              const needsReminder = vac.user_status === "applied" && days >= 4;
              const stColors = getStatusPillColors(vac.user_status);
              const initials = getCompanyInitials(vac.company);

              return (
                <div
                  key={vac.id}
                  data-app-row-id={vac.id}
                  onClick={() => {
                    setSelectedId(vac.id);
                    if (vac.user_status === "irrelevant") setPreviewTab("letter");
                    setFollowupError("");
                    setInterviewError("");
                  }}
                  className="px-10 py-5 flex items-start justify-between gap-5 cursor-pointer transition-colors relative"
                  style={{
                    backgroundColor: selected ? "var(--bg-surface)" : "transparent",
                  }}
                >
                  {selected && (
                    <span
                      className="absolute left-0 top-0 bottom-0 w-[3.5px]"
                      style={{ backgroundColor: "var(--accent-primary)" }}
                    />
                  )}

                  <div className="flex items-start gap-4 min-w-0 flex-1">
                    <div
                      className="w-11 h-11 rounded-full shrink-0 flex items-center justify-center text-[14px] font-bold border"
                      style={{
                        backgroundColor: "var(--bg-subtle)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-secondary)",
                      }}
                    >
                      {initials}
                    </div>

                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div
                        className="text-[16px] font-semibold leading-snug truncate"
                        style={{ color: "var(--text-primary)" }}
                        title={vac.title}
                      >
                        {vac.title}
                      </div>
                      <div className="text-[14px] truncate" style={{ color: "var(--text-secondary)" }}>
                        {vac.company || "Компания не указана"}
                        {vac.source ? ` · ${formatSourceLabel(vac.source)}` : ""}
                      </div>
                      <div className="pt-1 text-[14.5px] font-semibold tabular-nums" style={{ color: "var(--text-primary)" }}>
                        {sal || "Зарплата не указана"}
                      </div>
                      <div className="text-[13px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                        {formatDaysAgoRu(days)}
                        {filterPill === "skipped" && vac.feedback_reason ? ` · ${vac.feedback_reason}` : ""}
                      </div>
                    </div>
                  </div>

                  {/* Правая колонка строки: селект статуса и кнопка напоминания */}
                  <div
                    className="flex flex-col items-end gap-2.5 shrink-0"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {filterPill === "skipped" ? (
                      <button
                        type="button"
                        onClick={() => void handleRestoreToInbox(vac)}
                        className="btn-outline h-9 px-3.5 rounded-full text-[13.5px] font-medium inline-flex items-center gap-1.5"
                      >
                        <RotateCcw size={14} strokeWidth={1.85} />
                        <span>Вернуть во входящие</span>
                      </button>
                    ) : (
                      <>
                        <div className="relative inline-flex items-center">
                          <select
                            data-testid={`status-select-${vac.id}`}
                            value={vac.user_status}
                            onChange={(e) => void handleStatusChange(vac, e.target.value as UserVacancyStatus)}
                            className="appearance-none h-9 pl-4 pr-9 rounded-full border text-[13.5px] font-semibold outline-none cursor-pointer"
                            style={{
                              backgroundColor: stColors.bg,
                              borderColor: stColors.border,
                              color: stColors.color,
                            }}
                          >
                            {STATUS_OPTIONS.map((opt) => (
                              <option
                                key={opt.value}
                                value={opt.value}
                                style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
                              >
                                {opt.label}
                              </option>
                            ))}
                          </select>
                          <ChevronDown
                            size={15}
                            strokeWidth={2}
                            className="pointer-events-none absolute right-3"
                            style={{ color: stColors.color }}
                          />
                        </div>

                        {needsReminder && (
                          <button
                            type="button"
                            data-testid={`btn-followup-${vac.id}`}
                            onClick={() => void handleGenerateFollowup(vac)}
                            className="h-8 px-3.5 rounded-full border text-[13px] font-medium inline-flex items-center gap-1.5 transition-opacity hover:opacity-90 tabular-nums"
                            style={{
                              backgroundColor: "var(--status-mid-bg)",
                              borderColor: "var(--status-mid-border)",
                              color: "var(--status-mid)",
                            }}
                          >
                            <Bell size={13} strokeWidth={2} />
                            <span>{pluralDaysRu(days)} без ответа · Напомнить HR</span>
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
        )}

        {!isStudioExpanded && (
          <StudioResizeHandle
            isDragging={isResizingStudio}
            onMouseDown={handleResizeMouseDown}
            onDoubleClick={handleResizeDoubleClick}
            testId="apps-studio-resize-handle"
          />
        )}

        {/* Правая плавающая карточка предпросмотра выбранного отклика */}
        <aside
          data-testid="application-preview"
          className={`${
            isStudioExpanded
              ? "flex-1 min-w-0 my-4 mx-5"
              : "shrink-0 my-5 mr-5 ml-1"
          } rounded-2xl border p-6 flex flex-col overflow-hidden min-h-0`}
          style={{
            ...(isStudioExpanded ? {} : { width: `${studioWidth}px` }),
            backgroundColor: "var(--bg-studio)",
            borderColor: "var(--border-studio)",
            boxShadow: "var(--shadow-studio)",
          }}
        >
          {!selectedVac ? (
            <div className="h-full flex items-center justify-center text-[14.5px] text-center" style={{ color: "var(--text-muted)" }}>
              Выберите отклик в списке слева, чтобы посмотреть письмо и подготовить напоминание для HR
            </div>
          ) : (
            <div className="flex-1 min-h-0 flex flex-col gap-3.5">
              {/* Шапка предпросмотра (компактная полоса в широком режиме) */}
              {isStudioExpanded ? (
                <div
                  className="flex items-center justify-between gap-3 pb-3 border-b shrink-0 flex-wrap"
                  style={{ borderColor: "var(--border-hairline)" }}
                >
                  <div className="flex items-center gap-3 min-w-0 flex-1">
                    <button
                      type="button"
                      data-testid="btn-back-to-apps-list"
                      onClick={() => setStudioExpanded(false)}
                      className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0"
                    >
                      <ArrowLeft size={14} strokeWidth={2} />
                      <span>К списку откликов</span>
                    </button>
                    <div
                      className="w-9 h-9 rounded-lg border shrink-0 flex items-center justify-center text-[13px] font-bold"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-primary)",
                      }}
                    >
                      {getCompanyInitials(selectedVac.company)}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-[14.5px] font-bold truncate" style={{ color: "var(--text-primary)" }}>
                        {selectedVac.title}
                      </div>
                      <div className="text-[12.5px] truncate" style={{ color: "var(--text-muted)" }}>
                        {selectedVac.company || "Компания не указана"} · {formatDaysAgoRu(selectedDays)} · {selectedStatusLabel}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {selectedVac.url && (
                      <a
                        href={selectedVac.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1"
                      >
                        <span>Оригинал</span>
                        <ArrowUpRight size={14} strokeWidth={2} />
                      </a>
                    )}
                    <button
                      type="button"
                      onClick={() => void handleCopySummary(selectedVac)}
                      className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                    >
                      <Sparkles size={13.5} strokeWidth={1.85} />
                      <span>Скопировать сводку</span>
                    </button>
                    <button
                      type="button"
                      data-testid="btn-toggle-studio-expand"
                      onClick={toggleStudioExpanded}
                      title="Свернуть панель"
                      aria-label="Свернуть панель"
                      className="btn-outline h-8.5 w-8.5 rounded-xl inline-flex items-center justify-center"
                    >
                      <Minimize2 size={14.5} strokeWidth={2} />
                    </button>
                  </div>
                </div>
              ) : (
                <>
                  <div className="flex items-start gap-3.5 shrink-0">
                    <div
                      className="w-13 h-13 rounded-xl border shrink-0 flex items-center justify-center text-[16px] font-bold"
                      style={{
                        backgroundColor: "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-primary)",
                      }}
                    >
                      {getCompanyInitials(selectedVac.company)}
                    </div>
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex items-start justify-between gap-2">
                        <div className="text-[16px] font-bold truncate" style={{ color: "var(--text-primary)" }}>
                          {selectedVac.company || "Компания не указана"}
                        </div>
                        <button
                          type="button"
                          data-testid="btn-toggle-studio-expand"
                          onClick={toggleStudioExpanded}
                          title="Развернуть панель"
                          aria-label="Развернуть панель"
                          className="btn-outline h-8 w-8 rounded-lg inline-flex items-center justify-center shrink-0"
                          style={{ color: "var(--text-secondary)" }}
                        >
                          <Maximize2 size={14} strokeWidth={2} />
                        </button>
                      </div>
                      <div className="text-[14.5px] font-medium leading-snug line-clamp-2" style={{ color: "var(--text-primary)" }}>
                        {selectedVac.title}
                      </div>
                      <div className="text-[13px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                        {formatDaysAgoRu(selectedDays)} · {selectedStatusLabel}
                      </div>
                    </div>
                  </div>

                  {/* Ссылки действий */}
                  <div className="flex items-center gap-2 flex-wrap shrink-0">
                    {selectedVac.url && (
                      <a
                        href={selectedVac.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1"
                      >
                        <span>Оригинал</span>
                        <ArrowUpRight size={14} strokeWidth={2} />
                      </a>
                    )}
                    <button
                      type="button"
                      onClick={() => void handleCopySummary(selectedVac)}
                      className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                    >
                      <Sparkles size={13.5} strokeWidth={1.85} />
                      <span>Скопировать сводку</span>
                    </button>
                  </div>
                </>
              )}

              {/* Сегментированный переключатель: Отправленное письмо | Напомнить HR | К собеседованию */}
              {selectedVac.user_status !== "irrelevant" && (
                <div
                  className="flex items-center gap-1 p-1 rounded-xl border shrink-0"
                  style={{
                    backgroundColor: "var(--bg-subtle)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <button
                    type="button"
                    data-preview-tab="letter"
                    onClick={() => setPreviewTab("letter")}
                    className="flex-auto h-8.5 px-2 rounded-lg text-[12px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
                    style={
                      previewTab === "letter"
                        ? {
                            backgroundColor: "var(--bg-surface)",
                            color: "var(--accent-soft-text)",
                            boxShadow: "var(--shadow-card)",
                            fontWeight: 600,
                          }
                        : { color: "var(--text-secondary)" }
                    }
                  >
                    Отправленное письмо
                  </button>
                  <button
                    type="button"
                    data-preview-tab="followup"
                    onClick={() => setPreviewTab("followup")}
                    className="flex-auto h-8.5 px-2 rounded-lg text-[12px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center gap-1"
                    style={
                      previewTab === "followup"
                        ? {
                            backgroundColor: "var(--bg-surface)",
                            color: "var(--status-mid)",
                            boxShadow: "var(--shadow-card)",
                            fontWeight: 600,
                          }
                        : { color: "var(--text-secondary)" }
                    }
                  >
                    <Bell size={12} strokeWidth={2} className="shrink-0" />
                    <span>Напомнить HR</span>
                  </button>
                  <button
                    type="button"
                    data-preview-tab="interview"
                    onClick={() => setPreviewTab("interview")}
                    className="flex-auto h-8.5 px-2 rounded-lg text-[12px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center gap-1"
                    style={
                      previewTab === "interview"
                        ? {
                            backgroundColor: "var(--bg-surface)",
                            color: "var(--accent-soft-text)",
                            boxShadow: "var(--shadow-card)",
                            fontWeight: 600,
                          }
                        : { color: "var(--text-secondary)" }
                    }
                  >
                    <GraduationCap size={12.5} strokeWidth={2} className="shrink-0" />
                    <span>К собеседованию</span>
                  </button>
                </div>
              )}

              {/* Вкладка 1: Отправленное сопроводительное письмо */}
              {(previewTab === "letter" || selectedVac.user_status === "irrelevant") && (
                <div className="flex-1 min-h-0 flex flex-col gap-3">
                  <div
                    className="flex-1 min-h-0 rounded-xl border p-4 overflow-y-auto visible-scroll text-[14px] leading-[1.62] whitespace-pre-wrap"
                    style={{
                      backgroundColor: "var(--bg-letter)",
                      borderColor: "var(--border-hairline)",
                      color: selectedVac.cover_letter?.trim() ? "var(--text-primary)" : "var(--text-muted)",
                    }}
                  >
                    {selectedVac.cover_letter?.trim() || "Сопроводительное письмо для этого отклика не сохранялось."}
                  </div>

                  {selectedVac.cover_letter?.trim() && (
                    <button
                      type="button"
                      data-testid="btn-copy-sent-letter"
                      onClick={async () => {
                        const ok = await copyToClipboard(selectedVac.cover_letter);
                        onNotify(ok ? "Письмо скопировано" : "Ошибка копирования", ok ? "success" : "error");
                      }}
                      className="btn-outline w-full h-11 px-4 rounded-xl text-[14px] font-semibold inline-flex items-center justify-center gap-2 shrink-0"
                    >
                      <Copy size={15} strokeWidth={1.9} />
                      <span>Скопировать письмо</span>
                    </button>
                  )}
                </div>
              )}

              {/* Вкладка 2: Напомнить HR */}
              {previewTab === "followup" && selectedVac.user_status !== "irrelevant" && (
                <div data-testid="hr-followup-card" className="flex-1 min-h-0 flex flex-col gap-3">
                  <div className="flex items-center justify-between gap-2 shrink-0">
                    <span className="text-[13.5px] font-semibold" style={{ color: "var(--status-mid)" }}>
                      Текст напоминания для HR
                    </span>
                    <button
                      type="button"
                      data-testid="btn-generate-followup"
                      onClick={() => void handleGenerateFollowup(selectedVac)}
                      disabled={followupLoadingId === selectedVac.id}
                      className="text-[13px] font-medium inline-flex items-center gap-1.5 hover:underline"
                      style={{ color: "var(--accent-soft-text)" }}
                    >
                      {followupLoadingId === selectedVac.id ? (
                        <Loader2 size={13} strokeWidth={2} className="animate-spin" />
                      ) : (
                        <RefreshCw size={13} strokeWidth={1.9} />
                      )}
                      <span>
                        {followupLoadingId === selectedVac.id
                          ? "Генерирую..."
                          : followupMap[selectedVac.id]
                            ? "Переписать через ИИ"
                            : "Сгенерировать через ИИ"}
                      </span>
                    </button>
                  </div>

                  {followupError && (
                    <div
                      className="rounded-lg border px-3 py-2 text-[13px] shrink-0"
                      style={{
                        backgroundColor: "var(--status-danger-bg)",
                        borderColor: "var(--status-danger-border)",
                        color: "var(--status-danger)",
                      }}
                    >
                      {followupError}
                    </div>
                  )}

                  <div
                    className="letter-sheet flex-1 min-h-[140px] rounded-xl border flex flex-col overflow-hidden"
                    style={{
                      backgroundColor: "var(--bg-letter)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <textarea
                      value={currentFollowupText}
                      onChange={(e) =>
                        setFollowupMap((prev) => ({
                          ...prev,
                          [selectedVac.id]: e.target.value,
                        }))
                      }
                      className="flex-1 w-full p-4 bg-transparent text-[14px] leading-[1.6] resize-none border-0 outline-none visible-scroll"
                      style={{ color: "var(--text-primary)" }}
                    />
                  </div>

                  {selectedVac.contacts && (
                    <div className="text-[13px] shrink-0" style={{ color: "var(--text-secondary)" }}>
                      <span className="font-medium">Контакты: </span>
                      <span>{selectedVac.contacts}</span>
                    </div>
                  )}

                  <button
                    type="button"
                    data-testid="btn-copy-followup"
                    disabled={!currentFollowupText.trim()}
                    onClick={async () => {
                      const ok = await copyToClipboard(currentFollowupText.trim());
                      onNotify(ok ? "Напоминание для HR скопировано" : "Ошибка копирования", ok ? "success" : "error");
                    }}
                    className="btn-primary w-full h-11 px-5 rounded-xl text-[14.5px] font-semibold inline-flex items-center justify-center gap-2 shrink-0"
                  >
                    <Copy size={15.5} strokeWidth={1.9} />
                    <span>Скопировать напоминание</span>
                  </button>
                </div>
              )}

              {/* Вкладка 3: К собеседованию (Шпаргалка + Тренажёр и HR) */}
              {previewTab === "interview" && selectedVac.user_status !== "irrelevant" && (
                <div data-testid="interview-prep-card" className="flex-1 min-h-0 flex flex-col gap-3">
                  <div
                    className="grid grid-cols-2 gap-1 p-0.5 rounded-lg border shrink-0"
                    style={{
                      backgroundColor: "var(--bg-subtle)",
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    <button
                      type="button"
                      data-interview-mode="prep"
                      onClick={() => setInterviewMode("prep")}
                      className="h-8 px-2 rounded-md text-[12.5px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
                      style={
                        interviewMode === "prep"
                          ? {
                              backgroundColor: "var(--bg-surface)",
                              color: "var(--accent-soft-text)",
                              boxShadow: "var(--shadow-card)",
                              fontWeight: 600,
                            }
                          : { color: "var(--text-secondary)" }
                      }
                    >
                      Шпаргалка
                    </button>
                    <button
                      type="button"
                      data-interview-mode="simulator"
                      onClick={() => setInterviewMode("simulator")}
                      className="h-8 px-2 rounded-md text-[12.5px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
                      style={
                        interviewMode === "simulator"
                          ? {
                              backgroundColor: "var(--bg-surface)",
                              color: "var(--accent-soft-text)",
                              boxShadow: "var(--shadow-card)",
                              fontWeight: 600,
                            }
                          : { color: "var(--text-secondary)" }
                      }
                    >
                      Тренажёр и HR
                    </button>
                  </div>

                  {interviewMode === "simulator" ? (
                    <InterviewSimulatorPanel
                      vacancyId={selectedVac.id}
                      vacancyTitle={selectedVac.title}
                      company={selectedVac.company}
                      profileId={profileId}
                      genderMode={genderMode}
                      targetLanguage={targetLanguage}
                      isExpanded={isStudioExpanded}
                      onNotify={onNotify}
                      onRequestQuestion={(payload) => api.requestInterviewSimQuestion(payload)}
                      onEvaluateAnswer={(payload) => api.evaluateInterviewSimAnswer(payload)}
                      onSuggestHrReplies={(payload) => api.suggestHrReplies(payload)}
                      onTranscribeAudio={(payload) => api.transcribeInterviewAudio(payload)}
                    />
                  ) : !currentInterviewPrep ? (
                    interviewLoadingId === selectedVac.id ? (
                      <div
                        className="flex-1 min-h-0 rounded-xl border p-5 flex flex-col justify-center gap-3.5 animate-pulse"
                        style={{
                          backgroundColor: "var(--bg-surface)",
                          borderColor: "var(--border-hairline)",
                        }}
                      >
                        <div
                          className="flex items-center justify-center gap-2 text-[13.5px] font-medium"
                          style={{ color: "var(--text-secondary)" }}
                        >
                          <Loader2 size={15} strokeWidth={2} className="animate-spin" />
                          <span>Готовлю разбор к собеседованию...</span>
                        </div>
                        <div className="space-y-2.5 pt-1">
                          <div className="h-3.5 w-full rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                          <div className="h-3.5 w-5/6 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                          <div className="h-3.5 w-2/3 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                        </div>
                      </div>
                    ) : (
                      <div
                        className="flex-1 min-h-0 rounded-xl border p-5 flex flex-col items-center justify-center text-center gap-3.5"
                        style={{
                          backgroundColor: "var(--bg-surface)",
                          borderColor: "var(--border-hairline)",
                        }}
                      >
                        <div
                          className="w-11 h-11 rounded-2xl border flex items-center justify-center"
                          style={{
                            backgroundColor: "var(--accent-soft)",
                            borderColor: "var(--accent-soft-border)",
                            color: "var(--accent-soft-text)",
                          }}
                        >
                          <GraduationCap size={20} strokeWidth={1.9} />
                        </div>
                        <div className="space-y-1 max-w-[340px]">
                          <div className="text-[15px] font-semibold" style={{ color: "var(--text-primary)" }}>
                            Шпаргалка к собеседованию
                          </div>
                          <p className="text-[13px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                            Соберём вероятные вопросы интервьюера, честные ответы по вашему опыту, узкие места и
                            сильные вопросы для HR.
                          </p>
                        </div>

                        {interviewError && (
                          <div
                            className="w-full rounded-lg border px-3 py-2 text-[12.5px] text-left flex items-start gap-2"
                            style={{
                              backgroundColor: "var(--status-danger-bg)",
                              borderColor: "var(--status-danger-border)",
                              color: "var(--status-danger)",
                            }}
                          >
                            <AlertCircle size={14} strokeWidth={2} className="shrink-0 mt-0.5" />
                            <span>{interviewError}</span>
                          </div>
                        )}

                        <button
                          type="button"
                          data-testid="btn-generate-interview-prep"
                          onClick={() => void handleGenerateInterviewPrep(selectedVac, false)}
                          disabled={interviewLoadingId === selectedVac.id}
                          className="btn-primary w-full h-11 px-4 rounded-xl text-[14px] font-semibold inline-flex items-center justify-center gap-2"
                        >
                          <Sparkles size={15} strokeWidth={1.9} />
                          <span>Подготовить разбор к собеседованию</span>
                        </button>
                      </div>
                    )
                  ) : (
                    <>
                      {/* Мини-шапка с кнопкой Обновить + полноширинный переключатель без обрезания */}
                      <div className="space-y-2 shrink-0">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[13px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                            Шпаргалка к собеседованию
                          </span>
                          <button
                            type="button"
                            data-testid="btn-refresh-interview-prep"
                            onClick={() => void handleGenerateInterviewPrep(selectedVac, true)}
                            disabled={interviewLoadingId === selectedVac.id}
                            className="text-[12.5px] font-medium inline-flex items-center gap-1 shrink-0 hover:underline"
                            style={{ color: "var(--accent-soft-text)" }}
                            title="Обновить шпаргалку"
                          >
                            {interviewLoadingId === selectedVac.id ? (
                              <Loader2 size={12.5} strokeWidth={2} className="animate-spin" />
                            ) : (
                              <RefreshCw size={12.5} strokeWidth={1.9} />
                            )}
                            <span>Обновить</span>
                          </button>
                        </div>

                        <div
                          className="grid grid-cols-2 gap-1 p-0.5 rounded-lg border"
                          style={{
                            backgroundColor: "var(--bg-subtle)",
                            borderColor: "var(--border-hairline)",
                          }}
                        >
                          <button
                            type="button"
                            data-interview-subtab="qa"
                            onClick={() => setInterviewSubTab("qa")}
                            className="h-7.5 px-2 rounded-md text-[12px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
                            style={
                              interviewSubTab === "qa"
                                ? {
                                    backgroundColor: "var(--bg-surface)",
                                    color: "var(--accent-soft-text)",
                                    boxShadow: "var(--shadow-card)",
                                    fontWeight: 600,
                                  }
                                : { color: "var(--text-secondary)" }
                            }
                          >
                            Вопросы и честные ответы
                          </button>
                          <button
                            type="button"
                            data-interview-subtab="gaps"
                            onClick={() => setInterviewSubTab("gaps")}
                            className="h-7.5 px-2 rounded-md text-[12px] leading-none whitespace-nowrap font-medium transition-all inline-flex items-center justify-center"
                            style={
                              interviewSubTab === "gaps"
                                ? {
                                    backgroundColor: "var(--bg-surface)",
                                    color: "var(--accent-soft-text)",
                                    boxShadow: "var(--shadow-card)",
                                    fontWeight: 600,
                                  }
                                : { color: "var(--text-secondary)" }
                            }
                          >
                            Узкие места и вопросы HR
                          </button>
                        </div>
                      </div>

                      {interviewError && (
                        <div
                          className="rounded-lg border px-3 py-2 text-[12.5px] shrink-0"
                          style={{
                            backgroundColor: "var(--status-danger-bg)",
                            borderColor: "var(--status-danger-border)",
                            color: "var(--status-danger)",
                          }}
                        >
                          {interviewError}
                        </div>
                      )}

                      {/* Единая прокручиваемая область разбора (без переполнения карточки!) */}
                      <div className="flex-1 min-h-0 overflow-y-auto visible-scroll space-y-2.5 pr-0.5 pb-4">
                        {interviewSubTab === "qa" ? (
                          <>
                            {currentInterviewPrep.summary && (
                              <div
                                className="rounded-xl border px-3.5 py-2.5 text-[13px] leading-relaxed"
                                style={{
                                  backgroundColor: "var(--accent-soft)",
                                  borderColor: "var(--accent-soft-border)",
                                  color: "var(--accent-soft-text)",
                                }}
                              >
                                {currentInterviewPrep.summary}
                              </div>
                            )}

                            {currentInterviewPrep.questions_and_answers.length > 0 ? (
                              currentInterviewPrep.questions_and_answers.map((item, idx) => (
                                <div
                                  key={idx}
                                  className="rounded-xl border p-3.5 space-y-1.5"
                                  style={{
                                    backgroundColor: "var(--bg-letter)",
                                    borderColor: "var(--border-hairline)",
                                  }}
                                >
                                  <div
                                    className="text-[13.5px] font-semibold leading-snug"
                                    style={{ color: "var(--text-primary)" }}
                                  >
                                    {idx + 1}. {item.question}
                                  </div>
                                  {item.honest_answer && (
                                    <p
                                      className="text-[13px] leading-[1.54] whitespace-pre-wrap"
                                      style={{ color: "var(--text-secondary)" }}
                                    >
                                      {item.honest_answer}
                                    </p>
                                  )}
                                  {item.focus_point && (
                                    <div
                                      className="pt-0.5 flex items-start gap-1.5 text-[12px] font-medium"
                                      style={{ color: "var(--status-high)" }}
                                    >
                                      <Check size={12.5} strokeWidth={2.4} className="shrink-0 mt-0.5" />
                                      <span>{item.focus_point}</span>
                                    </div>
                                  )}
                                </div>
                              ))
                            ) : (
                              <div
                                className="rounded-xl border p-4 text-[13px] text-center"
                                style={{
                                  backgroundColor: "var(--bg-letter)",
                                  borderColor: "var(--border-hairline)",
                                  color: "var(--text-muted)",
                                }}
                              >
                                Список вопросов пуст. Нажмите «Обновить», чтобы пересобрать разбор.
                              </div>
                            )}

                            {currentInterviewPrep.talking_points.length > 0 && (
                              <div
                                className="rounded-xl border p-3.5 space-y-1.5"
                                style={{
                                  backgroundColor: "var(--card-pro-bg)",
                                  borderColor: "var(--card-pro-border)",
                                }}
                              >
                                <div className="text-[13px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                  Что подсветить из вашего опыта
                                </div>
                                <ul className="space-y-1.5 text-[13px] leading-[1.48]" style={{ color: "var(--text-primary)" }}>
                                  {currentInterviewPrep.talking_points.map((pt, i) => (
                                    <li key={i} className="flex items-start gap-2">
                                      <Check
                                        size={13.5}
                                        strokeWidth={2.3}
                                        className="shrink-0 mt-[3px]"
                                        style={{ color: "var(--status-high)" }}
                                      />
                                      <span>{pt}</span>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}

                            {currentInterviewPrep.test_task_tips &&
                              currentInterviewPrep.test_task_tips.length > 0 && (
                                <div
                                  className="rounded-xl border p-3.5 space-y-1.5"
                                  style={{
                                    backgroundColor: "var(--bg-letter)",
                                    borderColor: "var(--border-hairline)",
                                  }}
                                >
                                  <div className="text-[13px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                    Если предложат тестовое задание
                                  </div>
                                  <ul
                                    className="space-y-1.5 text-[13px] leading-[1.48]"
                                    style={{ color: "var(--text-secondary)" }}
                                  >
                                    {currentInterviewPrep.test_task_tips.map((tip, i) => (
                                      <li key={i} className="flex items-start gap-2">
                                        <Check
                                          size={13.5}
                                          strokeWidth={2.2}
                                          className="shrink-0 mt-[3px]"
                                          style={{ color: "var(--accent-soft-text)" }}
                                        />
                                        <span>{tip}</span>
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                          </>
                        ) : (
                          <>
                            <div
                              className="rounded-xl border p-3.5 space-y-2"
                              style={{
                                backgroundColor: "var(--card-caution-bg)",
                                borderColor: "var(--card-caution-border)",
                              }}
                            >
                              <div className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                Узкие места и честные ответы
                              </div>
                              {currentInterviewPrep.weak_spots.length > 0 ? (
                                <ul className="space-y-2 text-[13px] leading-[1.5]">
                                  {currentInterviewPrep.weak_spots.map((gap, i) => (
                                    <li key={i} className="flex items-start gap-2">
                                      <AlertTriangle
                                        size={14}
                                        strokeWidth={2}
                                        className="shrink-0 mt-[3px]"
                                        style={{ color: "var(--status-mid)" }}
                                      />
                                      <div style={{ color: "var(--text-primary)" }}>
                                        {gap.topic && gap.topic !== gap.advice && (
                                          <span className="font-semibold">{gap.topic}: </span>
                                        )}
                                        <span>{gap.advice}</span>
                                      </div>
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <p className="text-[13px]" style={{ color: "var(--text-muted)" }}>
                                  Явных пробелов по требованиям вакансии не выделено.
                                </p>
                              )}
                            </div>

                            <div
                              className="rounded-xl border p-3.5 space-y-2"
                              style={{
                                backgroundColor: "var(--bg-letter)",
                                borderColor: "var(--border-hairline)",
                              }}
                            >
                              <div className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                Вопросы для HR и команды
                              </div>
                              {currentInterviewPrep.questions_for_hr.length > 0 ? (
                                <ol
                                  className="space-y-2 text-[13px] leading-[1.5]"
                                  style={{ color: "var(--text-primary)" }}
                                >
                                  {currentInterviewPrep.questions_for_hr.map((q, idx) => (
                                    <li key={idx} className="flex items-start gap-2">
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
                                <p className="text-[13px]" style={{ color: "var(--text-muted)" }}>
                                  Вопросы появятся после обновления разбора.
                                </p>
                              )}
                            </div>
                          </>
                        )}
                      </div>

                      <button
                        type="button"
                        data-testid="btn-copy-interview-prep"
                        onClick={async () => {
                          const txt = formatInterviewPrepForCopy(selectedVac, currentInterviewPrep);
                          const ok = await copyToClipboard(txt);
                          onNotify(ok ? "Шпаргалка скопирована в буфер" : "Ошибка копирования", ok ? "success" : "error");
                        }}
                        className="btn-primary w-full h-10.5 px-4 rounded-xl text-[14px] font-semibold inline-flex items-center justify-center gap-2 shrink-0"
                      >
                        <Copy size={15} strokeWidth={1.9} />
                        <span>Скопировать шпаргалку</span>
                      </button>
                    </>
                  )}
                </div>
              )}
            </div>
          )}
        </aside>
      </div>
    </div>
  );
};
