import React, { useEffect, useRef, useState } from "react";
import {
  FolderOpen,
  Loader2,
  PlayCircle,
  RefreshCw,
  Save,
  Send,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  AiTaskSnapshot,
  GuiFormState,
  SchedulerInfo,
  SourceHealthItem,
  TgPollerStatus,
} from "../../api/types";
import { extractTimeHHMM } from "../../utils/vacancy";
import { RejectedVacanciesModal } from "./RejectedVacanciesModal";

interface AutopilotTabProps {
  form: GuiFormState;
  sourceHealth: SourceHealthItem[];
  lastCheckAt?: string;
  saving: boolean;
  isPipelineRunning: boolean;
  onChangeForm: (next: GuiFormState) => void;
  onSaveForm: (next?: GuiFormState) => Promise<void>;
  onRunPipeline: () => Promise<void>;
  onVacancyRestored?: () => Promise<void>;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const SOURCE_BADGE: Record<string, { abbr: string; bg: string; fg: string; title: string }> = {
  hh: { abbr: "hh", bg: "#DC2626", fg: "#FFFFFF", title: "hh.ru (HeadHunter)" },
  hh_kz: { abbr: "kz", bg: "#EF4444", fg: "#FFFFFF", title: "hh.kz (Казахстан)" },
  zarplata: { abbr: "З", bg: "#EAB308", fg: "#111827", title: "Зарплата.ру" },
  telegram: { abbr: "TG", bg: "#0EA5E9", fg: "#FFFFFF", title: "Telegram-каналы" },
  habr: { abbr: "Х", bg: "#475569", fg: "#FFFFFF", title: "Хабр Карьера" },
  getmatch: { abbr: "GM", bg: "#334155", fg: "#FFFFFF", title: "Getmatch" },
  geekjob: { abbr: "GJ", bg: "#6366F1", fg: "#FFFFFF", title: "Geekjob" },
  rabota: { abbr: "Р", bg: "#2563EB", fg: "#FFFFFF", title: "Работа.ру" },
  remotive: { abbr: "RM", bg: "#0D9488", fg: "#FFFFFF", title: "Remotive (EN)" },
  remoteok: { abbr: "RO", bg: "#EA580C", fg: "#FFFFFF", title: "RemoteOK (EN)" },
};

function getHonestSourceStatus(row: SourceHealthItem): {
  label: string;
  tone: "green" | "amber" | "red" | "gray";
} {
  if (!row.enabled) {
    return { label: "Выключена", tone: "gray" };
  }

  const code = String(row.health_code || "").trim().toLowerCase();
  if (code === "matched") {
    return { label: row.health_label || "Есть совпадения", tone: "green" };
  }
  if (code === "no_matches") {
    return { label: row.health_label || "Нет подходящих", tone: "amber" };
  }
  if (code === "empty_ok") {
    return { label: row.health_label || "0 по запросу", tone: "gray" };
  }
  if (code === "error") {
    return { label: row.health_label || "Ошибка сбора", tone: "red" };
  }
  if (code === "disabled") {
    return { label: row.health_label || "Выключена", tone: "gray" };
  }

  // Fallback по collected / matched / last_error при старом формате ответа
  if (row.last_error) {
    return { label: "Ошибка сбора", tone: "red" };
  }
  const collected = row.collected ?? 0;
  const matched = row.matched ?? 0;
  if (matched > 0) {
    return { label: "Есть совпадения", tone: "green" };
  }
  if (collected > 0 || row.total_fetched > 0) {
    return { label: "Нет подходящих", tone: "amber" };
  }
  return { label: "0 по запросу", tone: "gray" };
}

export const AutopilotTab: React.FC<AutopilotTabProps> = ({
  form,
  sourceHealth,
  lastCheckAt,
  saving,
  isPipelineRunning,
  onChangeForm,
  onSaveForm,
  onRunPipeline,
  onVacancyRestored,
  onNotify,
}) => {
  const [scheduler, setScheduler] = useState<SchedulerInfo | null>(null);
  const [schedulerLoading, setSchedulerLoading] = useState(false);

  const [poller, setPoller] = useState<TgPollerStatus | null>(null);
  const [pollerLoading, setPollerLoading] = useState(false);

  const [channelsModalOpen, setChannelsModalOpen] = useState(false);
  const [channelsText, setChannelsText] = useState((form.telegram_channels || []).join(", "));
  const [tgTask, setTgTask] = useState<AiTaskSnapshot | null>(null);

  const [logs, setLogs] = useState<string[]>([]);
  const [logsModalOpen, setLogsModalOpen] = useState(false);
  const [rejectionsModal, setRejectionsModal] = useState<{ source?: string; label?: string } | null>(null);

  const tgPollRef = useRef<number | null>(null);

  useEffect(() => {
    setChannelsText((form.telegram_channels || []).join(", "));
  }, [form.profile_id, form.telegram_channels]);

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const [sch, pol] = await Promise.all([api.getSchedulerStatus(), api.getTgPollerStatus()]);
        if (mounted) {
          setScheduler(sch);
          setPoller(pol);
        }
      } catch {
        // ignore
      }
    })();
    return () => {
      mounted = false;
      if (tgPollRef.current) window.clearInterval(tgPollRef.current);
    };
  }, []);

  useEffect(() => {
    if (!logsModalOpen && !isPipelineRunning) return;
    const pull = async () => {
      try {
        const res = await api.getLogs();
        setLogs(res.logs || []);
      } catch {
        // ignore
      }
    };
    void pull();
    const id = window.setInterval(pull, 2000);
    return () => window.clearInterval(id);
  }, [logsModalOpen, isPipelineRunning]);

  useEffect(() => {
    if (!channelsModalOpen && !logsModalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setChannelsModalOpen(false);
        setLogsModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [channelsModalOpen, logsModalOpen]);

  const handleToggleScheduler = async () => {
    if (schedulerLoading) return;
    setSchedulerLoading(true);
    try {
      const action = scheduler?.configured ? "disable" : "enable";
      const res = await api.toggleScheduler(action, 3);
      setScheduler(res);
      onNotify(
        res.message ||
          (action === "enable" ? "Фоновый поиск включён (каждые 3 часа)" : "Фоновый поиск выключен"),
        res.ok ? "success" : "error",
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка Планировщика Windows", "error");
    } finally {
      setSchedulerLoading(false);
    }
  };

  const handleRestartOrStartPoller = async () => {
    if (pollerLoading) return;
    setPollerLoading(true);
    try {
      if (poller?.running) {
        await api.toggleTgPoller("stop");
      }
      const res = await api.toggleTgPoller("start");
      setPoller(res);
      onNotify(res.message || "Фоновый процесс Telegram запущен", res.ok ? "success" : "error");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка управления Telegram-ботом", "error");
    } finally {
      setPollerLoading(false);
    }
  };

  const handleStopPoller = async () => {
    if (pollerLoading) return;
    setPollerLoading(true);
    try {
      const res = await api.toggleTgPoller("stop");
      setPoller(res);
      onNotify(res.message || "Фоновый процесс Telegram остановлен", res.ok ? "info" : "error");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка остановки", "error");
    } finally {
      setPollerLoading(false);
    }
  };

  const handleToggleAutostart = async (enabled: boolean) => {
    setPollerLoading(true);
    try {
      const res = await api.setTgPollerAutostart(enabled);
      setPoller(res);
      onNotify(
        res.message || (enabled ? "Автозапуск с Windows включён" : "Автозапуск с Windows выключен"),
        res.ok ? "success" : "error",
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка настройки автозапуска", "error");
    } finally {
      setPollerLoading(false);
    }
  };

  const handleToggleSource = async (sourceKey: string, enabled: boolean) => {
    const next: GuiFormState = {
      ...form,
      enabled_sources: { ...(form.enabled_sources || {}), [sourceKey]: enabled },
    };
    onChangeForm(next);
    await onSaveForm(next);
  };

  const handleDiscoverChannels = async (mode: "match" | "expand") => {
    try {
      const start = await api.startTgChannelsDiscovery({ mode, verify: true, form });
      setTgTask({
        task_id: start.task_id,
        status: "running",
        percent: 15,
        stage: "Подбираю активные Telegram-каналы...",
        steps: [],
        result: null,
        error: "",
      });
      if (tgPollRef.current) window.clearInterval(tgPollRef.current);
      tgPollRef.current = window.setInterval(async () => {
        try {
          const snap = await api.getTgChannelsStatus(start.task_id);
          setTgTask(snap);
          if (snap.status === "done") {
            if (tgPollRef.current) window.clearInterval(tgPollRef.current);
            const chs = (snap.result as { telegram_channels?: string[] } | null)?.telegram_channels;
            if (chs?.length) {
              const nextForm = { ...form, telegram_channels: chs };
              onChangeForm(nextForm);
              setChannelsText(chs.join(", "));
            }
            onNotify("Список Telegram-каналов обновлён", "success");
          } else if (snap.status === "error") {
            if (tgPollRef.current) window.clearInterval(tgPollRef.current);
            onNotify(snap.error || "Ошибка подбора каналов", "error");
          }
        } catch {
          if (tgPollRef.current) window.clearInterval(tgPollRef.current);
        }
      }, 900);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка подбора каналов", "error");
    }
  };

  const handleSaveChannels = async () => {
    const parsed = channelsText
      .split(/[,\n\s]+/)
      .map((s) => s.replace(/^@/, "").trim())
      .filter(Boolean);
    const next = { ...form, telegram_channels: parsed };
    onChangeForm(next);
    await onSaveForm(next);
    setChannelsModalOpen(false);
  };

  const orderedSources = [...sourceHealth].sort((a, b) => {
    const aEn = Boolean(form.enabled_sources?.[a.source] ?? a.enabled);
    const bEn = Boolean(form.enabled_sources?.[b.source] ?? b.enabled);
    if (aEn !== bEn) return aEn ? -1 : 1;
    const aScore = (a.applied ?? 0) * 100 + (a.matched ?? 0) * 10 + (a.collected ?? 0);
    const bScore = (b.applied ?? 0) * 100 + (b.matched ?? 0) * 10 + (b.collected ?? 0);
    return bScore - aScore;
  });

  const lastRunHHMM = extractTimeHHMM(lastCheckAt || sourceHealth.find((s) => s.last_run)?.last_run);
  const nextRunHHMM = extractTimeHHMM(scheduler?.next_run);
  const tgPreview = (form.telegram_channels || [])
    .slice(0, 2)
    .map((c) => `@${c.replace(/^@/, "")}`)
    .join(", ");

  return (
    <div className="space-y-3" data-testid="settings-tab-autopilot">
      {/* Верхний ряд из 2 компактных карточек */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {/* Карточка 1: Автоматический поиск в фоне */}
        <section
          className="rounded-2xl border p-3.5 flex flex-col justify-between gap-2.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-card)",
          }}
        >
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-3">
              <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Автоматический поиск в фоне
              </h2>

              <button
                type="button"
                role="switch"
                data-testid="scheduler-switch"
                aria-checked={Boolean(scheduler?.configured)}
                disabled={schedulerLoading}
                onClick={() => void handleToggleScheduler()}
                className="w-10 h-5.5 rounded-full p-0.5 transition-colors shrink-0 flex items-center"
                style={{
                  backgroundColor: scheduler?.configured ? "var(--accent-primary)" : "var(--border-strong)",
                  justifyContent: scheduler?.configured ? "flex-end" : "flex-start",
                }}
                title="Включить или выключить автопоиск"
              >
                <span className="w-4.5 h-4.5 rounded-full bg-white shadow-sm block" />
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <span
                className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[12px] font-medium"
                style={{
                  backgroundColor: scheduler?.configured ? "var(--status-high-bg)" : "var(--bg-subtle)",
                  color: scheduler?.configured ? "var(--status-high)" : "var(--text-secondary)",
                }}
              >
                <span
                  className="w-1.5 h-1.5 rounded-full"
                  style={{
                    backgroundColor: scheduler?.configured ? "var(--status-high-solid)" : "var(--text-muted)",
                  }}
                />
                <span>{scheduler?.configured ? "Активен · каждые 3 часа без окон" : "Выключен"}</span>
              </span>

              <span className="text-[12.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                {lastRunHHMM ? `Посл.: ${lastRunHHMM}` : "Ещё не запускался"}
                {scheduler?.configured && nextRunHHMM ? ` · След.: ${nextRunHHMM}` : ""}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="btn-run-pipeline-now"
              onClick={() => void onRunPipeline()}
              disabled={isPipelineRunning}
              className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5"
            >
              {isPipelineRunning ? (
                <Loader2 size={14} strokeWidth={2} className="animate-spin" />
              ) : (
                <PlayCircle size={15} strokeWidth={1.9} />
              )}
              <span>{isPipelineRunning ? "Проверяем площадки..." : "Запустить проверку сейчас"}</span>
            </button>

            <button
              type="button"
              onClick={() => void api.openOutput().catch(() => {})}
              className="btn-outline h-9 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5"
              style={{ color: "var(--text-secondary)" }}
            >
              <FolderOpen size={14} strokeWidth={1.8} />
              <span>Отчёты</span>
            </button>
          </div>
        </section>

        {/* Карточка 2: Мгновенные кнопки в Telegram-боте */}
        <section
          className="rounded-2xl border p-3.5 flex flex-col justify-between gap-2.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-card)",
          }}
        >
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Быстрые кнопки в Telegram
              </h2>
              <span
                className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[12px] font-medium shrink-0"
                style={{
                  backgroundColor: poller?.running ? "var(--status-high-bg)" : "var(--bg-subtle)",
                  color: poller?.running ? "var(--status-high)" : "var(--text-secondary)",
                }}
              >
                <span
                  className="w-1.5 h-1.5 rounded-full"
                  style={{
                    backgroundColor: poller?.running ? "var(--status-high-solid)" : "var(--text-muted)",
                  }}
                />
                <span>{poller?.running ? "Запущен" : "Остановлен"}</span>
              </span>
            </div>

            <label className="inline-flex items-center gap-2 text-[13px] cursor-pointer select-none">
              <input
                type="checkbox"
                checked={Boolean(poller?.autostart)}
                disabled={pollerLoading}
                onChange={(e) => void handleToggleAutostart(e.target.checked)}
                className="w-4 h-4 accent-[var(--accent-primary)] rounded"
              />
              <span style={{ color: "var(--text-secondary)" }}>Запускать автоматически вместе с Windows</span>
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void handleRestartOrStartPoller()}
              disabled={pollerLoading}
              className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
            >
              {pollerLoading ? (
                <Loader2 size={14} strokeWidth={2} className="animate-spin" />
              ) : (
                <RefreshCw size={14} strokeWidth={1.85} />
              )}
              <span>{poller?.running ? "Перезапустить" : "Запустить"}</span>
            </button>

            {poller?.running && (
              <button
                type="button"
                onClick={() => void handleStopPoller()}
                disabled={pollerLoading}
                className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium"
                style={{ color: "var(--text-secondary)" }}
              >
                Остановить
              </button>
            )}
          </div>
        </section>
      </div>

      {/* Нижняя карточка: Площадки поиска и их реальная польза (вся таблица целиком без скролла!) */}
      <section
        className="rounded-2xl border overflow-hidden"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div
          className="px-5 py-3 border-b flex flex-wrap items-center justify-between gap-2"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="flex items-baseline gap-2.5">
            <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Площадки поиска и их реальная польза
            </h2>
            <span className="text-[12.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
              ({orderedSources.length})
            </span>
          </div>

          <div className="flex items-center gap-2 text-[12.5px]">
            <button
              type="button"
              data-testid="btn-open-tg-channels-modal"
              onClick={() => setChannelsModalOpen(true)}
              className="btn-outline h-8 px-3 rounded-lg font-medium inline-flex items-center gap-1.5"
            >
              <Send size={13} strokeWidth={1.85} />
              <span>Telegram-каналы ({form.telegram_channels?.length ?? 0})</span>
            </button>

            <button
              type="button"
              data-testid="btn-open-logs-modal"
              onClick={() => setLogsModalOpen(true)}
              className="btn-outline h-8 px-3 rounded-lg font-medium inline-flex items-center gap-1.5"
              style={{ color: "var(--text-secondary)" }}
            >
              <Terminal size={13} strokeWidth={1.85} />
              <span>Лог сбора</span>
            </button>
          </div>
        </div>

        <div className="divide-y" style={{ borderColor: "var(--border-hairline)" }}>
          {orderedSources.map((row) => {
            const isEnabled = Boolean(form.enabled_sources?.[row.source] ?? row.enabled);
            const effectiveRow = { ...row, enabled: isEnabled };
            const status = getHonestSourceStatus(effectiveRow);
            const badge = SOURCE_BADGE[row.source] || {
              abbr: row.label.slice(0, 2).toUpperCase(),
              bg: "#64748B",
              fg: "#FFFFFF",
              title: row.label,
            };

            const statusColors =
              status.tone === "green"
                ? {
                    bg: "var(--status-high-bg)",
                    color: "var(--status-high)",
                    dot: "var(--status-high-solid)",
                  }
                : status.tone === "amber"
                  ? {
                      bg: "var(--status-mid-bg)",
                      color: "var(--status-mid)",
                      dot: "var(--status-mid-solid)",
                    }
                  : status.tone === "red"
                    ? {
                        bg: "var(--status-danger-bg)",
                        color: "var(--status-danger)",
                        dot: "var(--status-danger)",
                      }
                    : {
                        bg: "var(--bg-subtle)",
                        color: "var(--text-muted)",
                        dot: "var(--text-muted)",
                      };

            const collected = row.collected ?? 0;
            const matched = row.matched ?? 0;
            const rejectedCount =
              typeof row.rejected_count === "number"
                ? row.rejected_count
                : Math.max(0, collected - matched);

            return (
              <div
                key={row.source}
                data-source-row={row.source}
                className="px-5 py-2 grid grid-cols-[minmax(0,1.1fr)_48px_142px_minmax(0,1.55fr)] items-center gap-3"
              >
                <div className="flex items-center gap-3 min-w-0">
                  <span
                    className="w-7 h-7 rounded-full border shrink-0 flex items-center justify-center text-[11px] font-bold"
                    style={{
                      backgroundColor: badge.bg,
                      color: badge.fg,
                      borderColor: "var(--border-hairline)",
                    }}
                  >
                    {badge.abbr}
                  </span>
                  <div className="text-[13.5px] font-medium truncate" style={{ color: "var(--text-primary)" }}>
                    {badge.title}
                    {row.source === "telegram" && tgPreview ? (
                      <span className="text-[12px] font-normal ml-1.5" style={{ color: "var(--text-muted)" }}>
                        ({tgPreview}
                        {(form.telegram_channels?.length ?? 0) > 2 ? " и др." : ""})
                      </span>
                    ) : null}
                  </div>
                </div>

                <div>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={isEnabled}
                    disabled={saving}
                    onClick={() => void handleToggleSource(row.source, !isEnabled)}
                    className="w-9 h-5 rounded-full p-0.5 transition-colors flex items-center"
                    style={{
                      backgroundColor: isEnabled ? "var(--accent-primary)" : "var(--border-strong)",
                      justifyContent: isEnabled ? "flex-end" : "flex-start",
                    }}
                    title={isEnabled ? "Выключить площадку" : "Включить площадку"}
                  >
                    <span className="w-4 h-4 rounded-full bg-white shadow-sm block" />
                  </button>
                </div>

                <div>
                  <span
                    className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11.5px] font-medium whitespace-nowrap"
                    style={{ backgroundColor: statusColors.bg, color: statusColors.color }}
                    title={row.last_error || undefined}
                  >
                    <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: statusColors.dot }} />
                    <span>{status.label}</span>
                  </span>
                </div>

                <div
                  className="text-[12.5px] tabular-nums flex items-center justify-end gap-x-2 whitespace-nowrap"
                  style={{ color: "var(--text-secondary)" }}
                >
                  <span>
                    Собрано: <strong style={{ color: "var(--text-primary)" }}>{collected}</strong>
                  </span>
                  <span style={{ color: "var(--text-muted)" }}>·</span>
                  <span>
                    Подходящих: <strong style={{ color: "var(--text-primary)" }}>{matched}</strong>
                  </span>
                  {rejectedCount > 0 && (
                    <>
                      <span style={{ color: "var(--text-muted)" }}>·</span>
                      <button
                        type="button"
                        data-testid={`btn-source-rejections-${row.source}`}
                        onClick={() => setRejectionsModal({ source: row.source, label: badge.title })}
                        className="h-6.5 px-2 rounded-lg border text-[11.5px] font-semibold transition-colors hover:opacity-90"
                        style={{
                          backgroundColor: "var(--accent-soft)",
                          borderColor: "var(--accent-soft-border)",
                          color: "var(--accent-soft-text)",
                        }}
                      >
                        Почему отсеялись ({rejectedCount})
                      </button>
                    </>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Модалка «Почему отсеялись» */}
      {rejectionsModal && (
        <RejectedVacanciesModal
          source={rejectionsModal.source}
          sourceLabel={rejectionsModal.label}
          profileId={form.profile_id}
          onRestored={async () => {
            if (onVacancyRestored) await onVacancyRestored();
          }}
          onClose={() => setRejectionsModal(null)}
          onNotify={onNotify}
        />
      )}

      {/* Модалка настройки Telegram-каналов */}
      {channelsModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setChannelsModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[640px] max-h-[85vh] rounded-2xl border shadow-2xl flex flex-col overflow-hidden"
            style={{ backgroundColor: "var(--bg-elevated)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3 shrink-0"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div>
                <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Telegram-каналы с вакансиями
                </h3>
                <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                  Укажите открытые каналы через запятую или подберите подходящие автоматически
                </p>
              </div>
              <button
                type="button"
                onClick={() => setChannelsModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4 overflow-y-auto visible-scroll flex-1 min-h-0">
              <textarea
                rows={4}
                value={channelsText}
                onChange={(e) => setChannelsText(e.target.value)}
                placeholder="Укажите имена открытых Telegram-каналов через запятую..."
                className="w-full rounded-xl border p-3.5 text-[13px] font-mono-code outline-none resize-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleDiscoverChannels("match")}
                  disabled={tgTask?.status === "running"}
                  className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  <Sparkles size={13.5} strokeWidth={1.85} />
                  <span>Подобрать под профиль</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleDiscoverChannels("expand")}
                  disabled={tgTask?.status === "running"}
                  className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  <RefreshCw size={13.5} strokeWidth={1.85} />
                  <span>Расширить список</span>
                </button>
              </div>

              {tgTask && tgTask.status === "running" && (
                <div className="text-[12.5px] flex items-center gap-2" style={{ color: "var(--text-secondary)" }}>
                  <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  <span>
                    {tgTask.stage} ({tgTask.percent}%)
                  </span>
                </div>
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setChannelsModalOpen(false)}
                className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium"
              >
                Отмена
              </button>
              <button
                type="button"
                onClick={() => void handleSaveChannels()}
                disabled={saving}
                className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
              >
                <Save size={14} strokeWidth={1.9} />
                <span>Сохранить каналы</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Модалка живого лога сбора */}
      {logsModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setLogsModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[720px] max-h-[82vh] rounded-2xl border shadow-2xl flex flex-col overflow-hidden"
            style={{ backgroundColor: "var(--bg-elevated)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3 shrink-0"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Лог сбора вакансий
              </h3>
              <button
                type="button"
                onClick={() => setLogsModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div
              className="p-5 overflow-y-auto visible-scroll flex-1 min-h-[260px] font-mono-code text-[12px] space-y-1"
              style={{ backgroundColor: "var(--bg-letter)", color: "var(--text-secondary)" }}
            >
              {logs.length === 0 ? (
                <div>Лог последнего запуска пуст.</div>
              ) : (
                logs.slice(-80).map((line, i) => (
                  <div key={i} className="break-words">
                    {line}
                  </div>
                ))
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setLogsModalOpen(false)}
                className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold"
              >
                Закрыть
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
