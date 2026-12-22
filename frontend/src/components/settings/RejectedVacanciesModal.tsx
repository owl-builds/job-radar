import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertCircle, ArrowUpRight, Loader2, RefreshCw, RotateCcw, X } from "lucide-react";
import { api } from "../../api/client";
import type { RejectedVacancyItem, SourceRejectionsResponse } from "../../api/types";
import { formatSourceLabel } from "../../utils/vacancy";
import { sanitizeUiText } from "../../utils/v4";

interface RejectedVacanciesModalProps {
  source?: string;
  sourceLabel?: string;
  profileId?: string;
  onRestored: () => Promise<void> | void;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

export const RejectedVacanciesModal: React.FC<RejectedVacanciesModalProps> = ({
  source,
  sourceLabel,
  profileId,
  onRestored,
  onClose,
  onNotify,
}) => {
  const [data, setData] = useState<SourceRejectionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [activeReason, setActiveReason] = useState<string>("all");
  const [restoringId, setRestoringId] = useState<number | null>(null);

  const loadRejections = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await api.getSourceRejections({
        source: source || undefined,
        limit: 80,
        profile_id: profileId,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить отсеянные вакансии");
    } finally {
      setLoading(false);
    }
  }, [source, profileId]);

  useEffect(() => {
    void loadRejections();
  }, [loadRejections]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const filteredItems = useMemo(() => {
    const items = data?.items ?? [];
    if (activeReason === "all") return items;
    return items.filter((item) => item.reason_code === activeReason);
  }, [data?.items, activeReason]);

  const handleRestore = async (item: RejectedVacancyItem) => {
    if (restoringId !== null) return;
    setRestoringId(item.id);
    try {
      await api.restoreVacancy(item.id);
      setData((prev) => {
        if (!prev) return prev;
        const remaining = prev.items.filter((x) => x.id !== item.id);
        const byReason = prev.by_reason
          .map((r) =>
            r.code === item.reason_code ? { ...r, count: Math.max(0, r.count - 1) } : r,
          )
          .filter((r) => r.count > 0);
        return {
          ...prev,
          total_rejected: Math.max(0, prev.total_rejected - 1),
          by_reason: byReason,
          items: remaining,
        };
      });
      onNotify(`«${sanitizeUiText(item.title)}» возвращена во Входящие`, "success");
      await onRestored();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось вернуть вакансию во Входящие", "error");
    } finally {
      setRestoringId(null);
    }
  };

  const titleTarget = sourceLabel || (source ? formatSourceLabel(source) : "Все площадки");

  return (
    <div
      data-testid="modal-rejected-vacancies"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 animate-fade-up"
      style={{ backgroundColor: "rgba(0, 0, 0, 0.42)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Почему отсеялись вакансии"
        className="w-full max-w-[820px] max-h-[85vh] rounded-2xl border flex flex-col overflow-hidden"
        style={{
          backgroundColor: "var(--bg-elevated)",
          borderColor: "var(--border-strong)",
          boxShadow: "var(--shadow-popover)",
        }}
      >
        {/* Шапка */}
        <div
          className="px-6 py-4 border-b flex items-start justify-between gap-3 shrink-0"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="min-w-0">
            <h3 className="text-[17px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Почему отсеялись вакансии: {titleTarget}
            </h3>
            <p className="text-[13px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
              Прозрачный разбор причин фильтрации. Любую позицию можно вернуть во Входящие в 1 клик
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => void loadRejections()}
              disabled={loading}
              className="btn-outline h-8 px-2.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5"
            >
              <RefreshCw size={13} strokeWidth={1.9} className={loading ? "animate-spin" : ""} />
              <span>Обновить</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
              style={{ color: "var(--text-muted)" }}
              aria-label="Закрыть"
            >
              <X size={17} />
            </button>
          </div>
        </div>

        {/* Закреплённая сводка-чипы по причинам */}
        {data && data.by_reason.length > 0 && (
          <div
            className="px-6 py-3 border-b flex flex-wrap items-center gap-1.5 shrink-0"
            style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
          >
            <button
              type="button"
              data-reason-chip="all"
              onClick={() => setActiveReason("all")}
              className="h-7.5 px-3 rounded-lg border text-[12.5px] font-medium tabular-nums transition-colors"
              style={{
                backgroundColor: activeReason === "all" ? "var(--accent-soft)" : "var(--bg-surface)",
                borderColor: activeReason === "all" ? "var(--accent-soft-border)" : "var(--border-hairline)",
                color: activeReason === "all" ? "var(--accent-soft-text)" : "var(--text-secondary)",
              }}
            >
              Все: {data.total_rejected}
            </button>
            {data.by_reason.map((r) => {
              const active = activeReason === r.code;
              return (
                <button
                  key={r.code}
                  type="button"
                  data-reason-chip={r.code}
                  onClick={() => setActiveReason(active ? "all" : r.code)}
                  className="h-7.5 px-3 rounded-lg border text-[12.5px] font-medium tabular-nums transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                    borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                    color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                  }}
                >
                  {sanitizeUiText(r.label)}: {r.count}
                </button>
              );
            })}
          </div>
        )}

        {/* Список вакансий */}
        <div className="flex-1 min-h-0 overflow-y-auto visible-scroll px-6 py-4">
          {loading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
              <Loader2 size={16} strokeWidth={2} className="animate-spin" />
              <span>Загружаем причины отсева...</span>
            </div>
          ) : error ? (
            <div
              className="rounded-xl border p-4 flex items-center justify-between gap-3"
              style={{
                backgroundColor: "var(--status-danger-bg)",
                borderColor: "var(--status-danger-border)",
                color: "var(--status-danger)",
              }}
            >
              <div className="flex items-start gap-2 text-[13.5px]">
                <AlertCircle size={16} strokeWidth={2} className="shrink-0 mt-0.5" />
                <span>{error}</span>
              </div>
              <button
                type="button"
                onClick={() => void loadRejections()}
                className="btn-outline h-8.5 px-3.5 rounded-lg text-[13px] font-semibold shrink-0"
              >
                Повторить
              </button>
            </div>
          ) : filteredItems.length === 0 ? (
            <div className="py-12 text-center text-[14px]" style={{ color: "var(--text-muted)" }}>
              По выбранному фильтру отсеянных вакансий нет.
            </div>
          ) : (
            <div
              className="rounded-xl border divide-y overflow-hidden"
              style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
            >
              {filteredItems.map((item) => {
                const isRestoring = restoringId === item.id;
                return (
                  <div
                    key={item.id}
                    data-rejected-item-id={item.id}
                    className="px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-2 min-w-0">
                        {item.url ? (
                          <a
                            href={item.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-[14px] font-semibold hover:underline inline-flex items-center gap-1 min-w-0"
                            style={{ color: "var(--text-primary)" }}
                          >
                            <span className="truncate">{sanitizeUiText(item.title)}</span>
                            <ArrowUpRight size={13} strokeWidth={2} className="shrink-0 opacity-70" />
                          </a>
                        ) : (
                          <span className="text-[14px] font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                            {sanitizeUiText(item.title)}
                          </span>
                        )}

                        {typeof item.score === "number" && item.score > 0 && (
                          <span
                            className="px-2 py-0.5 rounded-md text-[11.5px] font-semibold tabular-nums shrink-0"
                            style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-secondary)" }}
                          >
                            {Math.round(item.score)}%
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                        <span className="truncate">{sanitizeUiText(item.company) || "Компания не указана"}</span>
                        {!source && item.source && (
                          <>
                            <span>·</span>
                            <span>{formatSourceLabel(item.source)}</span>
                          </>
                        )}
                        {item.salary_text && (
                          <>
                            <span>·</span>
                            <span className="tabular-nums">{sanitizeUiText(item.salary_text)}</span>
                          </>
                        )}
                      </div>

                      <div className="pt-0.5">
                        <span
                          className="inline-flex items-center px-2.5 py-0.5 rounded-md text-[12px] font-medium"
                          style={{
                            backgroundColor: "var(--status-mid-bg)",
                            color: "var(--status-mid)",
                          }}
                        >
                          {sanitizeUiText(item.reason_label)}
                        </span>
                      </div>
                    </div>

                    <button
                      type="button"
                      data-testid={`btn-restore-vacancy-${item.id}`}
                      onClick={() => void handleRestore(item)}
                      disabled={isRestoring}
                      className="btn-outline h-8.5 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 shrink-0 self-start sm:self-center whitespace-nowrap"
                    >
                      {isRestoring ? (
                        <Loader2 size={13} strokeWidth={2} className="animate-spin" />
                      ) : (
                        <RotateCcw size={13} strokeWidth={2} />
                      )}
                      <span>Вернуть во Входящие</span>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Футер */}
        <div
          className="px-6 py-3 border-t flex items-center justify-between gap-3 shrink-0"
          style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
        >
          <span className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
            Показано записей: {filteredItems.length}
          </span>
          <button
            type="button"
            onClick={onClose}
            className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium"
          >
            Закрыть
          </button>
        </div>
      </div>
    </div>
  );
};
