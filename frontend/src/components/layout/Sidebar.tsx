import React, { useEffect, useRef, useState } from "react";
import {
  BarChart3,
  Bookmark,
  Check,
  ChevronDown,
  Inbox,
  Loader2,
  Moon,
  Plus,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sun,
  Users,
  X,
} from "lucide-react";
import type {
  AppSection,
  ProfileSummary,
  SchedulerInfo,
  ThemeMode,
  UpdateStatusResponse,
  VacancyItem,
} from "../../api/types";
import {
  compactSidebarSalary,
  extractTimeHHMM,
  formatSourceLabel,
  getMatchMeta,
} from "../../utils/vacancy";

export interface InboxFilters {
  q: string;
  minScore: number;
  source: string;
  includeBorderline: boolean;
  sort: "urgent" | "score" | "newest";
}

export const OtklikLogoMark: React.FC<{ size?: number }> = ({ size = 30 }) => (
  <span
    className="inline-flex items-center justify-center rounded-lg shrink-0 border"
    style={{
      width: size,
      height: size,
      backgroundColor: "var(--bg-surface)",
      borderColor: "var(--border-hairline)",
      boxShadow: "var(--shadow-card)",
    }}
  >
    <svg width={size * 0.66} height={size * 0.66} viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="3" y="8" width="11" height="11" rx="3.2" fill="var(--text-muted)" fillOpacity="0.4" />
      <rect x="9" y="4" width="11" height="11" rx="3.2" fill="var(--accent-primary)" />
    </svg>
  </span>
);

export const ThemeToggle: React.FC<{
  theme: ThemeMode;
  onChangeTheme: (next: ThemeMode) => void;
}> = ({ theme, onChangeTheme }) => {
  return (
    <div
      data-testid="theme-toggle"
      className="inline-flex items-center rounded-xl p-0.5 border text-[12.5px] font-medium select-none shrink-0"
      style={{
        backgroundColor: "var(--bg-subtle)",
        borderColor: "var(--border-hairline)",
      }}
    >
      <button
        type="button"
        data-theme-btn="light"
        onClick={() => onChangeTheme("light")}
        className="h-7 px-2.5 rounded-lg inline-flex items-center gap-1.5 transition-all"
        style={{
          backgroundColor: theme === "light" ? "var(--bg-surface)" : "transparent",
          color: theme === "light" ? "var(--text-primary)" : "var(--text-muted)",
          boxShadow: theme === "light" ? "var(--shadow-card)" : "none",
        }}
      >
        <Sun size={13} strokeWidth={2} />
        <span>День</span>
      </button>
      <button
        type="button"
        data-theme-btn="dark"
        onClick={() => onChangeTheme("dark")}
        className="h-7 px-2.5 rounded-lg inline-flex items-center gap-1.5 transition-all"
        style={{
          backgroundColor: theme === "dark" ? "var(--bg-surface)" : "transparent",
          color: theme === "dark" ? "var(--text-primary)" : "var(--text-muted)",
          boxShadow: theme === "dark" ? "var(--shadow-card)" : "none",
        }}
      >
        <Moon size={13} strokeWidth={2} />
        <span>Ночь</span>
      </button>
    </div>
  );
};

interface SidebarProps {
  section: AppSection;
  onSelectSection: (next: AppSection) => void;
  inboxCount: number;
  applicationsCount: number;
  profiles: ProfileSummary[];
  activeProfileId: string;
  activeProfileName: string;
  onSwitchProfile: (profileId: string) => void;
  onCreateProfileQuick: () => void;
  theme: ThemeMode;
  onChangeTheme: (next: ThemeMode) => void;
  vacancies: VacancyItem[];
  selectedVacId: number | null;
  onSelectVacancy: (id: number) => void;
  loadingInbox: boolean;
  filters: InboxFilters;
  onChangeFilters: (patch: Partial<InboxFilters>) => void;
  availableSources: string[];
  profileMinScore: number;
  onRefreshInbox: () => void;
  onRunPipeline: () => void;
  isPipelineRunning: boolean;
  pipelineLogLine?: string;
  schedulerInfo?: SchedulerInfo;
  onOpenAutopilot: () => void;
  currentVersion?: string;
  updateStatus?: UpdateStatusResponse | null;
  onOpenUpdateModal?: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  section,
  onSelectSection,
  inboxCount,
  applicationsCount,
  profiles,
  activeProfileId,
  activeProfileName,
  onSwitchProfile,
  onCreateProfileQuick,
  theme,
  onChangeTheme,
  vacancies,
  selectedVacId,
  onSelectVacancy,
  loadingInbox,
  filters,
  onChangeFilters,
  availableSources,
  profileMinScore,
  onRefreshInbox,
  onRunPipeline,
  isPipelineRunning,
  pipelineLogLine,
  schedulerInfo,
  onOpenAutopilot,
  currentVersion = "4.3.0",
  updateStatus,
  onOpenUpdateModal,
}) => {
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const [filterOpen, setFilterOpen] = useState(false);

  const profileRef = useRef<HTMLDivElement>(null);
  const filterRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!profileMenuOpen && !filterOpen) return;
    const onDown = (e: MouseEvent) => {
      if (profileMenuOpen && profileRef.current && !profileRef.current.contains(e.target as Node)) {
        setProfileMenuOpen(false);
      }
      if (filterOpen && filterRef.current && !filterRef.current.contains(e.target as Node)) {
        setFilterOpen(false);
      }
    };
    window.addEventListener("mousedown", onDown);
    return () => window.removeEventListener("mousedown", onDown);
  }, [profileMenuOpen, filterOpen]);

  const hasCustomFilters =
    Boolean(filters.q.trim()) ||
    filters.minScore !== profileMinScore ||
    filters.source !== "all" ||
    filters.includeBorderline ||
    filters.sort !== "urgent";

  const nextRunHHMM = extractTimeHHMM(schedulerInfo?.next_run);
  const shortProfileLabel = activeProfileName.split("/")[0]?.trim() || activeProfileName;

  return (
    <aside
      data-testid="app-sidebar"
      className="w-[304px] xl:w-[312px] shrink-0 h-full border-r flex flex-col select-none relative z-20"
      style={{
        backgroundColor: "var(--bg-sidebar)",
        borderColor: "var(--border-sidebar)",
      }}
    >
      {/* 1. Воздушная шапка сайдбара: логотип + Отклик + День | Ночь */}
      <div className="px-5 pt-5 pb-4 flex items-center justify-between gap-2 shrink-0 relative" ref={profileRef}>
        <div className="flex items-center gap-2.5 min-w-0">
          <button
            type="button"
            onClick={() => onSelectSection("inbox")}
            className="shrink-0"
            aria-label="На главную Отклик"
          >
            <OtklikLogoMark size={30} />
          </button>

          <div className="min-w-0">
            <button
              type="button"
              onClick={() => onSelectSection("inbox")}
              className="block text-[18px] font-bold tracking-[-0.02em] leading-tight truncate"
              style={{ color: "var(--text-primary)" }}
            >
              Отклик
            </button>

            {profiles.length > 1 && (
              <button
                type="button"
                data-testid="profile-switcher"
                onClick={() => setProfileMenuOpen((v) => !v)}
                className="inline-flex items-center gap-0.5 text-[11.5px] font-medium leading-tight max-w-[128px] transition-colors hover:underline mt-0.5"
                style={{ color: "var(--text-muted)" }}
                title={`Активный профиль: ${activeProfileName}`}
              >
                <span className="truncate">{shortProfileLabel}</span>
                <ChevronDown size={11.5} strokeWidth={2} className="shrink-0" />
              </button>
            )}
          </div>
        </div>

        <ThemeToggle theme={theme} onChangeTheme={onChangeTheme} />

        {profileMenuOpen && (
          <div
            className="absolute left-4 right-4 top-full mt-1 rounded-xl border p-1.5 z-50 animate-fade-up space-y-0.5"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-popover)",
            }}
          >
            {profiles.map((p) => {
              const active = p.id === activeProfileId;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => {
                    setProfileMenuOpen(false);
                    if (!active) onSwitchProfile(p.id);
                  }}
                  className="w-full px-3 py-2 rounded-lg text-left text-[13px] flex items-center justify-between gap-2 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "transparent",
                    color: active ? "var(--accent-soft-text)" : "var(--text-primary)",
                  }}
                >
                  <span className="truncate font-medium">{p.name}</span>
                  {active && <Check size={14} strokeWidth={2.2} className="shrink-0" />}
                </button>
              );
            })}
            <div className="my-1 border-t" style={{ borderColor: "var(--border-hairline)" }} />
            <button
              type="button"
              onClick={() => {
                setProfileMenuOpen(false);
                onCreateProfileQuick();
              }}
              className="w-full px-3 py-2 rounded-lg text-left text-[13px] font-medium flex items-center gap-1.5 transition-colors hover:bg-[var(--bg-subtle)]"
              style={{ color: "var(--accent-soft-text)" }}
            >
              <Plus size={14} strokeWidth={2} />
              <span>Новый профиль</span>
            </button>
          </div>
        )}
      </div>

      {/* 2. Главная навигация (4 пункта) */}
      <nav className="px-3.5 pb-3.5 space-y-1 shrink-0" aria-label="Основная навигация">
        {(
          [
            {
              id: "inbox" as const,
              label: "Входящие",
              count: inboxCount,
              icon: <Inbox size={18} strokeWidth={1.85} />,
            },
            {
              id: "applications" as const,
              label: "Мои отклики",
              count: applicationsCount,
              icon: <Bookmark size={18} strokeWidth={1.85} />,
            },
            {
              id: "insights" as const,
              label: "Аналитика рынка",
              count: null,
              icon: <BarChart3 size={18} strokeWidth={1.85} />,
            },
            {
              id: "settings" as const,
              label: "Профиль и автопилот",
              count: null,
              icon: <Users size={18} strokeWidth={1.85} />,
            },
          ] as const
        ).map((item) => {
          const active = section === item.id;
          return (
            <button
              key={item.id}
              type="button"
              data-nav-section={item.id}
              onClick={() => onSelectSection(item.id)}
              className="w-full h-10 px-3.5 rounded-xl flex items-center gap-3 text-[14.5px] font-medium transition-all text-left"
              style={{
                backgroundColor: active ? "var(--bg-sidebar-active)" : "transparent",
                color: active ? "var(--accent-soft-text)" : "var(--text-primary)",
                boxShadow: active ? "var(--shadow-sidebar-active)" : "none",
              }}
            >
              <span
                className="shrink-0"
                style={{ color: active ? "var(--accent-primary)" : "var(--text-muted)" }}
              >
                {item.icon}
              </span>
              <span className="truncate">{item.label}</span>
              {item.count !== null && (
                <span
                  className="text-[13.5px] font-semibold tabular-nums shrink-0"
                  style={{ color: active ? "var(--accent-soft-text)" : "var(--text-muted)" }}
                >
                  · {item.count}
                </span>
              )}
            </button>
          );
        })}
      </nav>

      {/* Разделитель */}
      <div className="mx-5 border-t shrink-0" style={{ borderColor: "var(--border-hairline)" }} />

      {/* 3. Секция «Новые совпадения» с фильтрами и явной кнопкой «Искать» */}
      <div className="px-4 pt-3.5 pb-2 flex items-center justify-between gap-1.5 shrink-0 relative" ref={filterRef}>
        <span className="text-[12.5px] font-semibold whitespace-nowrap truncate" style={{ color: "var(--text-muted)" }}>
          Новые совпадения
        </span>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            data-testid="inbox-filters-btn"
            onClick={() => setFilterOpen((v) => !v)}
            className="h-7 px-2 rounded-lg text-[12px] font-medium inline-flex items-center gap-1 transition-colors whitespace-nowrap"
            style={{
              backgroundColor: filterOpen || hasCustomFilters ? "var(--accent-soft)" : "transparent",
              color: filterOpen || hasCustomFilters ? "var(--accent-soft-text)" : "var(--text-secondary)",
            }}
            title={`Фильтры очереди (от ${filters.minScore}%)`}
          >
            <SlidersHorizontal size={12.5} strokeWidth={1.9} />
            <span>Фильтры</span>
          </button>

          <button
            type="button"
            data-testid="btn-sidebar-search"
            onClick={() => {
              if (!isPipelineRunning) {
                onRunPipeline();
              } else {
                onRefreshInbox();
              }
            }}
            disabled={isPipelineRunning}
            className="h-7 px-2.5 rounded-lg border text-[12px] font-semibold inline-flex items-center gap-1.5 transition-colors whitespace-nowrap shrink-0"
            style={{
              backgroundColor: isPipelineRunning ? "var(--accent-soft)" : "var(--bg-surface)",
              borderColor: isPipelineRunning ? "var(--accent-soft-border)" : "var(--border-hairline)",
              color: isPipelineRunning ? "var(--accent-soft-text)" : "var(--text-primary)",
            }}
            title="Запустить поиск новых вакансий по площадкам"
          >
            <RefreshCw
              size={12.5}
              strokeWidth={2}
              className={isPipelineRunning || loadingInbox ? "animate-spin" : ""}
            />
            <span>{isPipelineRunning ? "Ищем..." : "Искать"}</span>
          </button>
        </div>

        {/* Поповер фильтров */}
        {filterOpen && (
          <div
            data-testid="inbox-filters-popover"
            className="absolute left-4 top-full mt-1.5 w-[310px] max-h-[calc(100vh-355px)] overflow-y-auto visible-scroll rounded-2xl border p-4 space-y-3 z-50 animate-fade-up"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-popover)",
            }}
          >
            <div className="flex items-center justify-between">
              <span className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Фильтры очереди
              </span>
              <button
                type="button"
                onClick={() => setFilterOpen(false)}
                className="p-1 rounded-md hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть фильтры"
              >
                <X size={15} strokeWidth={1.9} />
              </button>
            </div>

            <div
              className="h-9 px-3 rounded-xl border flex items-center gap-2"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <Search size={14} strokeWidth={1.85} style={{ color: "var(--text-muted)" }} />
              <input
                value={filters.q}
                onChange={(e) => onChangeFilters({ q: e.target.value })}
                placeholder="Поиск по названию, компании..."
                className="flex-1 min-w-0 bg-transparent text-[13px] outline-none"
              />
              {filters.q && (
                <button
                  type="button"
                  onClick={() => onChangeFilters({ q: "" })}
                  style={{ color: "var(--text-muted)" }}
                  aria-label="Очистить поиск"
                >
                  <X size={13} strokeWidth={2} />
                </button>
              )}
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[13px]">
                <span className="font-medium" style={{ color: "var(--text-secondary)" }}>
                  Минимальный порог
                </span>
                <span className="font-semibold tabular-nums" style={{ color: "var(--text-primary)" }}>
                  от {filters.minScore}%
                </span>
              </div>
              <input
                type="range"
                min={0}
                max={95}
                step={5}
                value={filters.minScore}
                onChange={(e) => onChangeFilters({ minScore: Number(e.target.value) })}
                className="w-full accent-[var(--accent-primary)]"
              />
            </div>

            <div className="space-y-1">
              <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Площадка
              </label>
              <select
                value={filters.source}
                onChange={(e) => onChangeFilters({ source: e.target.value })}
                className="w-full h-9 px-3 rounded-xl border text-[13px]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <option value="all">Все площадки</option>
                {availableSources.map((src) => (
                  <option key={src} value={src}>
                    {formatSourceLabel(src)}
                  </option>
                ))}
              </select>
            </div>

            <div className="space-y-1">
              <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Сортировка
              </label>
              <select
                value={filters.sort}
                onChange={(e) => onChangeFilters({ sort: e.target.value as InboxFilters["sort"] })}
                className="w-full h-9 px-3 rounded-xl border text-[13px]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <option value="urgent">Сначала срочные и сильные</option>
                <option value="score">По проценту совпадения</option>
                <option value="newest">Сначала самые свежие</option>
              </select>
            </div>

            <label className="flex items-start gap-2.5 text-[13px] cursor-pointer">
              <input
                type="checkbox"
                checked={filters.includeBorderline}
                onChange={(e) => {
                  const checked = e.target.checked;
                  onChangeFilters({
                    includeBorderline: checked,
                    minScore: checked ? Math.min(filters.minScore, 35) : profileMinScore,
                  });
                }}
                className="mt-0.5 accent-[var(--accent-primary)]"
              />
              <span style={{ color: "var(--text-secondary)" }}>
                Показывать пограничные и сомнительные (35-64%)
              </span>
            </label>

            <div
              className="pt-3 border-t flex items-center justify-between gap-2"
              style={{ borderColor: "var(--border-hairline)" }}
            >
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
                className="text-[12.5px] font-medium hover:underline"
                style={{ color: "var(--text-muted)" }}
              >
                Сбросить
              </button>
              <button
                type="button"
                onClick={() => {
                  setFilterOpen(false);
                  onRunPipeline();
                }}
                disabled={isPipelineRunning}
                className="btn-primary h-8 px-3.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5"
              >
                <RefreshCw size={12.5} strokeWidth={2} className={isPipelineRunning ? "animate-spin" : ""} />
                <span>Запустить сбор</span>
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Живая полоска статуса сбора в шапке списка */}
      {isPipelineRunning && (
        <div
          data-testid="sidebar-search-status-bar"
          className="mx-3.5 mb-2 rounded-xl border px-3 py-2 flex items-center gap-2 text-[12px] font-medium shrink-0 animate-fade-up"
          style={{
            backgroundColor: "var(--accent-soft)",
            borderColor: "var(--accent-soft-border)",
            color: "var(--accent-soft-text)",
          }}
          title={pipelineLogLine || "Ищем вакансии на подключённых площадках..."}
        >
          <Loader2 size={13.5} strokeWidth={2.2} className="animate-spin shrink-0" />
          <span className="truncate">
            {pipelineLogLine ? `Ищем вакансии: ${pipelineLogLine}` : "Ищем вакансии..."}
          </span>
        </div>
      )}

      {/* 4. Воздушный список карточек очереди с явно видимым скроллбаром */}
      <div className="flex-1 min-h-0 overflow-y-auto visible-scroll px-3.5 pb-4 space-y-1.5">
        {loadingInbox && vacancies.length === 0 ? (
          <div className="px-3 py-6 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
            Обновляю очередь...
          </div>
        ) : vacancies.length === 0 ? (
          <div className="space-y-2.5 pt-1">
            <div
              data-testid="sidebar-queue-empty"
              className="rounded-xl border px-3.5 py-3 flex items-center justify-center gap-2 text-[13.5px] font-medium"
              style={{
                backgroundColor: "var(--bg-surface)",
                borderColor: "var(--border-hairline)",
                color: "var(--text-muted)",
              }}
            >
              <Check size={15} strokeWidth={2} />
              <span>Очередь разобрана</span>
            </div>
            {hasCustomFilters && (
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
                className="w-full text-center text-[13px] font-medium hover:underline"
                style={{ color: "var(--accent-soft-text)" }}
              >
                Сбросить фильтры
              </button>
            )}
          </div>
        ) : (
          vacancies.map((vac) => {
            const isSelected = section === "inbox" && selectedVacId === vac.id;
            const meta = getMatchMeta(vac.score);
            const shortSal = compactSidebarSalary(vac.salary);
            const dotColor =
              meta.tone === "high" || meta.tone === "good"
                ? "var(--status-high-solid)"
                : meta.tone === "mid"
                  ? "var(--status-mid-solid)"
                  : "var(--status-danger)";

            return (
              <button
                key={vac.id}
                type="button"
                data-vacancy-id={vac.id}
                onClick={() => onSelectVacancy(vac.id)}
                className="w-full px-3.5 py-3 rounded-xl text-left transition-all block hover:bg-[var(--bg-hover)]"
                style={{
                  backgroundColor: isSelected ? "var(--bg-sidebar-active)" : "transparent",
                  boxShadow: isSelected ? "var(--shadow-sidebar-active)" : "none",
                }}
              >
                <div className="flex items-start gap-2.5">
                  <span
                    className="w-2 h-2 rounded-full shrink-0 mt-[7px]"
                    style={{ backgroundColor: dotColor }}
                    title={meta.label}
                  />
                  <div className="min-w-0 flex-1">
                    <div
                      className="text-[14px] leading-[1.35] truncate"
                      style={{
                        color: "var(--text-primary)",
                        fontWeight: isSelected ? 600 : 500,
                      }}
                      title={vac.title}
                    >
                      {vac.title}
                    </div>
                    <div
                      className="mt-1 text-[13px] truncate tabular-nums"
                      style={{ color: "var(--text-muted)" }}
                    >
                      {vac.company || "Компания не указана"}
                      {shortSal ? ` · ${shortSal}` : ""}
                    </div>
                  </div>
                </div>
              </button>
            );
          })
        )}
      </div>

      {/* 5. Нижняя пилюля статуса автопилота и строка версии/обновления */}
      <div className="px-4 pt-3 pb-2.5 border-t shrink-0 space-y-2" style={{ borderColor: "var(--border-hairline)" }}>
        <button
          type="button"
          data-testid="sidebar-autopilot-pill"
          onClick={onOpenAutopilot}
          className="w-full px-3.5 py-2 rounded-full border text-[12.5px] font-medium flex items-center justify-center gap-2 transition-opacity hover:opacity-90"
          style={{
            backgroundColor: isPipelineRunning
              ? "var(--accent-soft)"
              : schedulerInfo?.configured
                ? "var(--status-high-bg)"
                : "var(--bg-subtle)",
            borderColor: isPipelineRunning
              ? "var(--accent-soft-border)"
              : schedulerInfo?.configured
                ? "var(--status-high-border)"
                : "var(--border-hairline)",
            color: isPipelineRunning
              ? "var(--accent-soft-text)"
              : schedulerInfo?.configured
                ? "var(--status-high)"
                : "var(--text-secondary)",
          }}
        >
          {isPipelineRunning ? (
            <>
              <Loader2 size={14} strokeWidth={2} className="animate-spin shrink-0" />
              <span className="truncate">Проверяем новые вакансии...</span>
            </>
          ) : schedulerInfo?.configured ? (
            <>
              <span
                className="w-2 h-2 rounded-full shrink-0"
                style={{ backgroundColor: "var(--status-high-solid)" }}
              />
              <span className="truncate tabular-nums">
                Автопилот активен{nextRunHHMM ? ` · след. поиск в ${nextRunHHMM}` : ""}
              </span>
            </>
          ) : (
            <>
              <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: "var(--text-muted)" }} />
              <span className="truncate">Автопилот на паузе</span>
            </>
          )}
        </button>

        <div className="px-1 flex items-center justify-between gap-2 min-h-[20px]">
          <span className="text-[11px] font-medium tabular-nums" style={{ color: "var(--text-muted)" }}>
            v{currentVersion}
          </span>
          {updateStatus?.update_available && !updateStatus?.dismissed && (
            <button
              type="button"
              data-testid="sidebar-update-badge"
              onClick={onOpenUpdateModal}
              className="h-5 px-2 rounded-md border text-[11px] font-semibold inline-flex items-center gap-1 transition-opacity hover:opacity-90 whitespace-nowrap"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
              title="Открыть описание обновления"
            >
              <span>Доступна v{updateStatus.latest_version}</span>
            </button>
          )}
        </div>
      </div>
    </aside>
  );
};
