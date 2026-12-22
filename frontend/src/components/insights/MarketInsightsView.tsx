import React, { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  BarChart3,
  Check,
  CheckCircle2,
  Cpu,
  Database,
  Loader2,
  RefreshCw,
  Wallet,
} from "lucide-react";
import { api } from "../../api/client";
import type { MarketInsightsResponse } from "../../api/types";
import { formatRubAmount, formatRubCompactK } from "../../utils/v4";

interface MarketInsightsViewProps {
  profileId: string;
  profileName: string;
  isPipelineRunning: boolean;
  onRunPipeline: () => void;
  onOpenResumeRecommendations: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const SOURCE_MINI_BADGE: Record<string, { abbr: string; bg: string; fg: string }> = {
  hh: { abbr: "hh", bg: "#DC2626", fg: "#FFFFFF" },
  hh_kz: { abbr: "kz", bg: "#EF4444", fg: "#FFFFFF" },
  zarplata: { abbr: "З", bg: "#EAB308", fg: "#111827" },
  telegram: { abbr: "TG", bg: "#0EA5E9", fg: "#FFFFFF" },
  habr: { abbr: "Х", bg: "#475569", fg: "#FFFFFF" },
  getmatch: { abbr: "GM", bg: "#334155", fg: "#FFFFFF" },
  geekjob: { abbr: "GJ", bg: "#6366F1", fg: "#FFFFFF" },
  rabota: { abbr: "Р", bg: "#2563EB", fg: "#FFFFFF" },
  remotive: { abbr: "RM", bg: "#0D9488", fg: "#FFFFFF" },
  remoteok: { abbr: "RO", bg: "#EA580C", fg: "#FFFFFF" },
};

function pluralGrowthPointsRu(count: number): string {
  const n = Math.abs(count) % 100;
  const n1 = n % 10;
  if (n > 10 && n < 20) return `${count} точек роста`;
  if (n1 === 1) return `${count} точка роста`;
  if (n1 >= 2 && n1 <= 4) return `${count} точки роста`;
  return `${count} точек роста`;
}

function pluralByVacanciesRu(count: number): string {
  const n = Math.abs(count) % 100;
  const n1 = n % 10;
  if (n1 === 1 && n !== 11) return `По ${count} вакансии с вилкой`;
  return `По ${count} вакансиям с вилкой`;
}

function getSourceBadge(source: string): { abbr: string; bg: string; fg: string } {
  const key = source.toLowerCase().split(":")[0];
  if (SOURCE_MINI_BADGE[key]) return SOURCE_MINI_BADGE[key];
  if (key === "tg") return SOURCE_MINI_BADGE.telegram;
  return {
    abbr: (key.slice(0, 2) || "П").toUpperCase(),
    bg: "#64748B",
    fg: "#FFFFFF",
  };
}

const InsightsSkeleton: React.FC = () => (
  <div className="space-y-4 animate-pulse" data-testid="market-insights-skeleton">
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
      {[0, 1, 2, 3].map((i) => (
        <div
          key={i}
          className="rounded-2xl border p-4 space-y-3"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="h-3.5 w-32 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
          <div className="h-7 w-24 rounded-lg" style={{ backgroundColor: "var(--bg-subtle)" }} />
          <div className="h-3 w-36 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
        </div>
      ))}
    </div>
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <div
        className="lg:col-span-7 rounded-2xl border p-5 space-y-4"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="flex items-center justify-between gap-3">
          <div className="h-5 w-64 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
          <div className="h-8 w-36 rounded-xl" style={{ backgroundColor: "var(--bg-subtle)" }} />
        </div>
        <div className="space-y-3.5 pt-2">
          {[88, 74, 62, 54, 46, 38].map((w, idx) => (
            <div key={idx} className="space-y-1.5">
              <div className="flex justify-between">
                <div className="h-3.5 w-40 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                <div className="h-3.5 w-14 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
              </div>
              <div className="h-2 rounded-full" style={{ backgroundColor: "var(--bg-subtle)", width: `${w}%` }} />
            </div>
          ))}
        </div>
      </div>
      <div
        className="lg:col-span-5 rounded-2xl border p-5 space-y-4"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="h-5 w-56 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
        <div className="space-y-3 pt-2">
          {[95, 62, 34, 18].map((w, idx) => (
            <div key={idx} className="h-5 rounded-lg" style={{ backgroundColor: "var(--bg-subtle)", width: `${w}%` }} />
          ))}
        </div>
        <div className="pt-4 space-y-2.5 border-t" style={{ borderColor: "var(--border-hairline)" }}>
          {[0, 1, 2, 3].map((idx) => (
            <div key={idx} className="h-6 rounded-lg" style={{ backgroundColor: "var(--bg-subtle)" }} />
          ))}
        </div>
      </div>
    </div>
  </div>
);

export const MarketInsightsView: React.FC<MarketInsightsViewProps> = ({
  profileId,
  profileName,
  isPipelineRunning,
  onRunPipeline,
  onOpenResumeRecommendations,
  onNotify,
}) => {
  const [data, setData] = useState<MarketInsightsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");

  const loadInsights = useCallback(
    async (isManual = false) => {
      if (isManual) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError("");
      try {
        const res = await api.getMarketInsights(profileId, isManual);
        setData(res);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Не удалось загрузить аналитику рынка";
        setError(msg);
        if (isManual) onNotify(msg, "error");
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [profileId, onNotify],
  );

  useEffect(() => {
    void loadInsights(false);
  }, [loadInsights]);

  const topSkills = (data?.top_demanded_skills || []).slice(0, 8);
  const maxSkillCount = topSkills.reduce((acc, s) => Math.max(acc, s.count || 0), 1);
  const skillsInProfileCount = topSkills.filter((s) => s.in_profile).length;
  const skillsMissingCount = topSkills.length - skillsInProfileCount;

  const sourceRows = (data?.source_funnel || []).slice(0, 6);

  const matchSharePct =
    data && data.total_analyzed > 0
      ? Math.min(100, Math.round((data.matching_count / data.total_analyzed) * 100))
      : 0;

  const salaryRangeText =
    data?.salary_p25_rub && data?.salary_p75_rub
      ? `25-75%: ${formatRubCompactK(data.salary_p25_rub)} - ${formatRubCompactK(data.salary_p75_rub)}`
      : data?.salary_sample_count
        ? pluralByVacanciesRu(data.salary_sample_count)
        : "Недостаточно вакансий с вилкой";

  const funnelStages = data
    ? [
        {
          id: "inbox",
          label: "Входящие",
          value: data.funnel.inbox,
          color: "var(--accent-primary)",
          pct: 100,
        },
        {
          id: "applied",
          label: "Отклики",
          value: data.funnel.applied,
          color: "var(--accent-primary)",
          pct:
            data.funnel.inbox > 0
              ? Math.min(100, Math.round((data.funnel.applied / data.funnel.inbox) * 100))
              : 0,
        },
        {
          id: "interview",
          label: "Собеседования",
          value: data.funnel.interview,
          color: "var(--status-mid-solid)",
          pct:
            data.funnel.applied > 0
              ? Math.min(100, Math.round((data.funnel.interview / data.funnel.applied) * 100))
              : 0,
        },
        {
          id: "offer",
          label: "Офферы",
          value: data.funnel.offer,
          color: "var(--status-high-solid)",
          pct:
            data.funnel.interview > 0
              ? Math.min(100, Math.round((data.funnel.offer / data.funnel.interview) * 100))
              : 0,
        },
      ]
    : [];

  const funnelBase = Math.max(1, data?.funnel.inbox ?? 0, data?.funnel.applied ?? 0);
  const hasLowData = Boolean(
    data &&
      data.total_analyzed === 0 &&
      topSkills.length === 0 &&
      sourceRows.every((r) => r.collected === 0 && r.matched === 0),
  );

  return (
    <main
      data-testid="market-insights-view"
      className="flex-1 min-w-0 h-full overflow-y-auto visible-scroll"
      style={{ backgroundColor: "var(--bg-settings-canvas)" }}
    >
      <div className="max-w-[1160px] mx-auto w-full px-8 py-5 flex flex-col gap-4">
        {/* Шапка раздела */}
        <header className="flex flex-wrap items-center justify-between gap-3 shrink-0">
          <div className="min-w-0">
            <h1
              className="text-[24px] font-bold tracking-[-0.02em] leading-tight"
              style={{ color: "var(--text-primary)" }}
            >
              Аналитика рынка
            </h1>
            <p className="text-[13px] mt-0.5 truncate" style={{ color: "var(--text-muted)" }}>
              Сводка по нише и воронке откликов для профиля «{profileName}»
            </p>
          </div>

          <button
            type="button"
            data-testid="btn-refresh-insights"
            onClick={() => void loadInsights(true)}
            disabled={loading || refreshing}
            className="btn-outline h-8.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0"
          >
            <RefreshCw
              size={13.5}
              strokeWidth={1.9}
              className={loading || refreshing ? "animate-spin" : ""}
            />
            <span>Обновить</span>
          </button>
        </header>

        {/* Состояние первичной загрузки */}
        {loading && !data ? (
          <InsightsSkeleton />
        ) : error && !data ? (
          <section
            data-testid="market-insights-error"
            className="rounded-2xl border p-6 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4"
            style={{
              backgroundColor: "var(--status-danger-bg)",
              borderColor: "var(--status-danger-border)",
              color: "var(--status-danger)",
            }}
          >
            <div className="flex items-start gap-3">
              <AlertCircle size={18} strokeWidth={2} className="shrink-0 mt-0.5" />
              <div className="space-y-0.5">
                <div className="text-[14.5px] font-semibold">Не удалось получить аналитику рынка</div>
                <div className="text-[13px]" style={{ color: "var(--text-primary)" }}>
                  {error}
                </div>
              </div>
            </div>
            <button
              type="button"
              onClick={() => void loadInsights(false)}
              className="btn-outline h-9 px-4 rounded-xl text-[13px] font-semibold shrink-0"
            >
              Повторить
            </button>
          </section>
        ) : data ? (
          <>
            {/* Верхний ряд: 4 чистые карточки-метрики */}
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5 shrink-0">
              {/* Метрика 1 */}
              <div
                data-testid="insight-kpi-analyzed"
                className="rounded-2xl border px-4.5 py-3.5 flex flex-col justify-between gap-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <div
                  className="flex items-center justify-between gap-2 text-[12px] font-medium"
                  style={{ color: "var(--text-secondary)" }}
                >
                  <span className="truncate" title="Проанализировано вакансий">
                    Проанализировано вакансий
                  </span>
                  <Database size={14.5} strokeWidth={1.85} className="shrink-0" style={{ color: "var(--text-muted)" }} />
                </div>
                <div
                  className="text-[26px] font-bold tracking-[-0.02em] leading-none tabular-nums"
                  style={{ color: "var(--text-primary)" }}
                >
                  {data.total_analyzed}
                </div>
                <div className="text-[12px] truncate tabular-nums" style={{ color: "var(--text-muted)" }}>
                  {typeof data.avg_score === "number" && data.avg_score > 0
                    ? `Средняя оценка по нише: ${Math.round(data.avg_score)}%`
                    : "Учтены все проверенные площадки"}
                </div>
              </div>

              {/* Метрика 2 */}
              <div
                data-testid="insight-kpi-matching"
                className="rounded-2xl border px-4.5 py-3.5 flex flex-col justify-between gap-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <div
                  className="flex items-center justify-between gap-2 text-[12px] font-medium"
                  style={{ color: "var(--text-secondary)" }}
                >
                  <span className="truncate" title="Подходящих совпадений">
                    Подходящих совпадений
                  </span>
                  <CheckCircle2 size={14.5} strokeWidth={1.85} className="shrink-0" style={{ color: "var(--status-high)" }} />
                </div>
                <div
                  className="text-[26px] font-bold tracking-[-0.02em] leading-none tabular-nums"
                  style={{ color: "var(--text-primary)" }}
                >
                  {data.matching_count}
                </div>
                <div className="text-[12px] truncate tabular-nums" style={{ color: "var(--text-muted)" }}>
                  {data.total_analyzed > 0
                    ? `${matchSharePct}% прошли порог вашего профиля`
                    : "Появятся после первого поиска"}
                </div>
              </div>

              {/* Метрика 3 */}
              <div
                data-testid="insight-kpi-salary"
                className="rounded-2xl border px-4.5 py-3.5 flex flex-col justify-between gap-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <div
                  className="flex items-center justify-between gap-2 text-[12px] font-medium"
                  style={{ color: "var(--text-secondary)" }}
                >
                  <span className="truncate" title="Медианная зарплата по нише">
                    Медианная зарплата по нише
                  </span>
                  <Wallet size={14.5} strokeWidth={1.85} className="shrink-0" style={{ color: "var(--text-muted)" }} />
                </div>
                <div
                  className="text-[24px] xl:text-[26px] font-bold tracking-[-0.02em] leading-none tabular-nums truncate"
                  style={{ color: data.salary_median_rub ? "var(--text-primary)" : "var(--text-muted)" }}
                >
                  {data.salary_median_rub ? formatRubAmount(data.salary_median_rub) : "Мало данных"}
                </div>
                <div className="text-[12px] truncate tabular-nums" style={{ color: "var(--text-muted)" }}>
                  {salaryRangeText}
                </div>
              </div>

              {/* Метрика 4 */}
              <div
                data-testid="insight-kpi-ollama"
                className="rounded-2xl border px-4.5 py-3.5 flex flex-col justify-between gap-2"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <div
                  className="flex items-center justify-between gap-2 text-[12px] font-medium"
                  style={{ color: "var(--text-secondary)" }}
                >
                  <span className="truncate" title="Статус локального резерва Ollama">
                    Статус локального резерва Ollama
                  </span>
                  <Cpu
                    size={14.5}
                    strokeWidth={1.85}
                    className="shrink-0"
                    style={{ color: data.ollama.active ? "var(--status-high)" : "var(--text-muted)" }}
                  />
                </div>
                <div className="flex items-center min-h-[28px]">
                  {data.ollama.active ? (
                    <span
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[13px] font-semibold max-w-full"
                      style={{
                        backgroundColor: "var(--status-high-bg)",
                        borderColor: "var(--status-high-border)",
                        color: "var(--status-high)",
                      }}
                      title={`Активен: ${data.ollama.model || "локальная модель"}`}
                    >
                      <span
                        className="w-2 h-2 rounded-full shrink-0"
                        style={{ backgroundColor: "var(--status-high-solid)" }}
                      />
                      <span className="truncate">
                        Активен: {data.ollama.model || "локальная модель"}
                      </span>
                    </span>
                  ) : (
                    <span
                      className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[13px] font-semibold"
                      style={{
                        backgroundColor: "var(--bg-subtle)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-secondary)",
                      }}
                    >
                      <span
                        className="w-2 h-2 rounded-full shrink-0"
                        style={{ backgroundColor: "var(--text-muted)" }}
                      />
                      <span>Облачный режим</span>
                    </span>
                  )}
                </div>
                <div className="text-[12px] truncate" style={{ color: "var(--text-muted)" }}>
                  {data.ollama.active
                    ? "Подхватит оценку при лимитах облака"
                    : "Работает на облачных провайдерах"}
                </div>
              </div>
            </div>

            {/* Graceful-состояние, если вакансий ещё совсем нет */}
            {hasLowData ? (
              <section
                data-testid="market-insights-empty"
                className="rounded-2xl border px-8 py-12 flex flex-col items-center text-center gap-3.5"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <div
                  className="w-12 h-12 rounded-2xl border flex items-center justify-center"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    borderColor: "var(--accent-soft-border)",
                    color: "var(--accent-soft-text)",
                  }}
                >
                  <BarChart3 size={22} strokeWidth={1.9} />
                </div>
                <div className="space-y-1 max-w-[480px]">
                  <h2 className="text-[17px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Данных по рынку пока недостаточно
                  </h2>
                  <p className="text-[13.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
                    Запустите сбор вакансий: после анализа первых позиций здесь появятся медианные зарплаты,
                    востребованные навыки и статистика по площадкам.
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-center gap-2.5 pt-1">
                  <button
                    type="button"
                    onClick={onRunPipeline}
                    disabled={isPipelineRunning}
                    className="btn-primary h-10 px-5 rounded-xl text-[14px] font-semibold inline-flex items-center gap-2"
                  >
                    {isPipelineRunning && <Loader2 size={15} strokeWidth={2} className="animate-spin" />}
                    <span>{isPipelineRunning ? "Проверяем площадки..." : "Проверить новые вакансии"}</span>
                  </button>
                  <button
                    type="button"
                    onClick={onOpenResumeRecommendations}
                    className="btn-outline h-10 px-4 rounded-xl text-[14px] font-medium inline-flex items-center gap-1.5"
                  >
                    <span>Усилить резюме</span>
                    <ArrowRight size={14} strokeWidth={2} />
                  </button>
                </div>
              </section>
            ) : (
              /* Нижний ряд: 2 чистые белые карточки divide-y */
              <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-stretch">
                {/* Левая нижняя карточка: Что чаще всего требуют работодатели */}
                <section
                  data-testid="insights-skills-card"
                  className="lg:col-span-7 rounded-2xl border divide-y overflow-hidden flex flex-col"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    boxShadow: "var(--shadow-card)",
                  }}
                >
                  <div
                    className="px-5 py-3.5 flex items-center justify-between gap-3 shrink-0"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <div className="min-w-0">
                      <h2
                        className="text-[15.5px] font-semibold tracking-[-0.01em] truncate"
                        style={{ color: "var(--text-primary)" }}
                      >
                        Что чаще всего требуют работодатели
                      </h2>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 mt-0.5 text-[12px]" style={{ color: "var(--text-muted)" }}>
                        <span className="inline-flex items-center gap-1.5">
                          <span
                            className="w-2 h-2 rounded-full"
                            style={{ backgroundColor: "var(--status-high-solid)" }}
                          />
                          <span>Есть в профиле</span>
                        </span>
                        <span className="inline-flex items-center gap-1.5">
                          <span
                            className="w-2 h-2 rounded-full"
                            style={{ backgroundColor: "var(--status-mid-solid)" }}
                          />
                          <span>Часто просят на рынке</span>
                        </span>
                      </div>
                    </div>

                    <button
                      type="button"
                      data-testid="btn-insights-strengthen-resume"
                      onClick={onOpenResumeRecommendations}
                      className="btn-primary h-8.5 px-3.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
                    >
                      <span>Усилить резюме</span>
                      <ArrowRight size={14} strokeWidth={2.1} />
                    </button>
                  </div>

                  <div className="px-5 py-4 flex-1 flex flex-col justify-between gap-3.5">
                    {topSkills.length === 0 ? (
                      <div
                        className="flex-1 flex flex-col items-center justify-center py-10 text-center text-[13.5px]"
                        style={{ color: "var(--text-muted)" }}
                      >
                        Навыки появятся, когда Отклик проанализирует больше свежих вакансий по профилю.
                      </div>
                    ) : (
                      <>
                        <div className="space-y-3">
                          {topSkills.map((item) => {
                            const barPct = Math.max(8, Math.round((item.count / maxSkillCount) * 100));
                            return (
                              <div key={item.skill} className="space-y-1.5">
                                <div className="flex items-center justify-between gap-2 text-[13.5px] leading-snug">
                                  <div className="flex items-center gap-2 min-w-0">
                                    <span
                                      className="font-medium truncate"
                                      style={{ color: "var(--text-primary)" }}
                                      title={item.skill}
                                    >
                                      {item.skill}
                                    </span>
                                    {item.in_profile ? (
                                      <span
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11.5px] font-medium shrink-0"
                                        style={{
                                          backgroundColor: "var(--status-high-bg)",
                                          color: "var(--status-high)",
                                        }}
                                      >
                                        <Check size={11.5} strokeWidth={2.5} />
                                        <span>Есть в профиле</span>
                                      </span>
                                    ) : (
                                      <span
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11.5px] font-medium shrink-0"
                                        style={{
                                          backgroundColor: "var(--status-mid-bg)",
                                          color: "var(--status-mid)",
                                        }}
                                      >
                                        <span
                                          className="w-1.5 h-1.5 rounded-full"
                                          style={{ backgroundColor: "var(--status-mid-solid)" }}
                                        />
                                        <span>Часто просят на рынке</span>
                                      </span>
                                    )}
                                  </div>

                                  <span
                                    className="text-[12.5px] font-semibold tabular-nums shrink-0 whitespace-nowrap"
                                    style={{ color: "var(--text-secondary)" }}
                                  >
                                    {item.count}
                                    {item.share_pct > 0 ? ` (${item.share_pct}%)` : ""}
                                  </span>
                                </div>

                                <div
                                  className="h-2 w-full rounded-full overflow-hidden"
                                  style={{ backgroundColor: "var(--bg-subtle)" }}
                                >
                                  <div
                                    className="h-full rounded-full transition-all"
                                    style={{
                                      width: `${barPct}%`,
                                      backgroundColor: item.in_profile
                                        ? "var(--status-high-solid)"
                                        : "var(--status-mid-solid)",
                                    }}
                                  />
                                </div>
                              </div>
                            );
                          })}
                        </div>

                        <div
                          className="pt-3 border-t flex items-center justify-between gap-2 text-[12.5px]"
                          style={{ borderColor: "var(--border-hairline)", color: "var(--text-muted)" }}
                        >
                          <span className="tabular-nums">
                            Покрытие топ-требований: {skillsInProfileCount} из {topSkills.length} в вашем профиле
                          </span>
                          {skillsMissingCount > 0 && (
                            <span style={{ color: "var(--status-mid)" }} className="font-medium tabular-nums">
                              {pluralGrowthPointsRu(skillsMissingCount)}
                            </span>
                          )}
                        </div>
                      </>
                    )}
                  </div>
                </section>

                {/* Правая нижняя карточка: Ваша воронка и эффективность площадок */}
                <section
                  data-testid="insights-funnel-card"
                  className="lg:col-span-5 rounded-2xl border divide-y overflow-hidden flex flex-col"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    boxShadow: "var(--shadow-card)",
                  }}
                >
                  <div
                    className="px-5 py-3.5 shrink-0"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <h2
                      className="text-[15.5px] font-semibold tracking-[-0.01em]"
                      style={{ color: "var(--text-primary)" }}
                    >
                      Ваша воронка и эффективность площадок
                    </h2>
                    <p className="text-[12px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                      Путь от входящих совпадений до приглашений и офферов
                    </p>
                  </div>

                  {/* Блок 1: Воронка */}
                  <div
                    className="px-5 py-3.5 space-y-2.5 shrink-0"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    {funnelStages.map((stage, idx) => {
                      const widthPct =
                        stage.value > 0
                          ? Math.max(6, Math.round((stage.value / funnelBase) * 100))
                          : 0;
                      return (
                        <div key={stage.id} className="grid grid-cols-[112px_1fr_84px] items-center gap-2.5">
                          <span
                            className="text-[13px] font-medium truncate"
                            style={{ color: "var(--text-secondary)" }}
                          >
                            {stage.label}
                          </span>
                          <div
                            className="h-2.5 rounded-full overflow-hidden"
                            style={{ backgroundColor: "var(--bg-subtle)" }}
                          >
                            {widthPct > 0 && (
                              <div
                                className="h-full rounded-full transition-all"
                                style={{
                                  width: `${widthPct}%`,
                                  backgroundColor: stage.color,
                                }}
                              />
                            )}
                          </div>
                          <div className="text-right tabular-nums whitespace-nowrap">
                            <span className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                              {stage.value}
                            </span>
                            {idx > 0 && (
                              <span className="text-[11.5px] ml-1" style={{ color: "var(--text-muted)" }}>
                                ({stage.pct}%)
                              </span>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  {/* Блок 2: Компактный рейтинг площадок */}
                  <div className="px-5 py-3.5 flex-1 flex flex-col">
                    <div
                      className="grid grid-cols-[1fr_58px_64px_56px] gap-2 pb-2 border-b text-[11.5px] font-semibold"
                      style={{ borderColor: "var(--border-hairline)", color: "var(--text-muted)" }}
                    >
                      <span>Площадка</span>
                      <span className="text-right">Собрано</span>
                      <span className="text-right">Подошло</span>
                      <span className="text-right">Отклики</span>
                    </div>

                    {sourceRows.length === 0 ? (
                      <div
                        className="flex-1 flex items-center justify-center py-6 text-[13px] text-center"
                        style={{ color: "var(--text-muted)" }}
                      >
                        Статистика по площадкам появится после запуска сбора.
                      </div>
                    ) : (
                      <div className="divide-y" style={{ borderColor: "var(--border-hairline)" }}>
                        {sourceRows.map((row) => {
                          const badge = getSourceBadge(row.source);
                          return (
                            <div
                              key={row.source}
                              className="py-2 grid grid-cols-[1fr_58px_64px_56px] gap-2 items-center text-[13px]"
                              style={{ borderColor: "var(--border-hairline)" }}
                            >
                              <div className="flex items-center gap-2 min-w-0">
                                <span
                                  className="w-5.5 h-5.5 rounded-md border text-[10px] font-bold inline-flex items-center justify-center shrink-0"
                                  style={{
                                    backgroundColor: badge.bg,
                                    color: badge.fg,
                                    borderColor: "var(--border-hairline)",
                                  }}
                                >
                                  {badge.abbr}
                                </span>
                                <span
                                  className="font-medium truncate"
                                  style={{ color: "var(--text-primary)" }}
                                  title={row.label}
                                >
                                  {row.label}
                                </span>
                              </div>
                              <span
                                className="text-right tabular-nums"
                                style={{ color: "var(--text-muted)" }}
                              >
                                {row.collected}
                              </span>
                              <span
                                className="text-right font-semibold tabular-nums"
                                style={{ color: row.matched > 0 ? "var(--text-primary)" : "var(--text-muted)" }}
                              >
                                {row.matched}
                              </span>
                              <span
                                className="text-right font-semibold tabular-nums"
                                style={{ color: row.applied > 0 ? "var(--accent-soft-text)" : "var(--text-muted)" }}
                              >
                                {row.applied}
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                </section>
              </div>
            )}
          </>
        ) : null}
      </div>
    </main>
  );
};
