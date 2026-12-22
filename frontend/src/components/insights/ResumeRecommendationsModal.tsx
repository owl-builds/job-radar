import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertCircle, Check, Copy, Loader2, Plus, RefreshCw, Sparkles, X } from "lucide-react";
import { api } from "../../api/client";
import type { ResumeRecommendationsResponse } from "../../api/types";
import { copyToClipboard } from "../../utils/vacancy";

type RecModalTab = "phrasing" | "queries";

interface ResumeRecommendationsModalProps {
  profileId: string;
  profileName: string;
  existingQueries: string[];
  onAddQueryToProfile: (query: string) => Promise<boolean>;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

export const ResumeRecommendationsModal: React.FC<ResumeRecommendationsModalProps> = ({
  profileId,
  profileName,
  existingQueries,
  onAddQueryToProfile,
  onClose,
  onNotify,
}) => {
  const [tab, setTab] = useState<RecModalTab>("phrasing");
  const [data, setData] = useState<ResumeRecommendationsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [savingQueryKey, setSavingQueryKey] = useState<string | null>(null);

  const normalizedExisting = useMemo(
    () => new Set((existingQueries || []).map((q) => q.trim().toLowerCase()).filter(Boolean)),
    [existingQueries],
  );

  const loadRecommendations = useCallback(
    async (force = false) => {
      setLoading(true);
      setError("");
      try {
        const res = await api.getResumeRecommendations({ profile_id: profileId, force });
        setData(res);
      } catch (err) {
        const msg = err instanceof Error ? err.message : "Не удалось сформировать рекомендации";
        setError(msg);
      } finally {
        setLoading(false);
      }
    },
    [profileId],
  );

  useEffect(() => {
    void loadRecommendations(false);
  }, [loadRecommendations]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const handleCopyPhrase = async (id: string, phrase: string) => {
    const ok = await copyToClipboard(phrase);
    if (ok) {
      setCopiedId(id);
      window.setTimeout(() => {
        setCopiedId((cur) => (cur === id ? null : cur));
      }, 2000);
    }
    onNotify(ok ? "Фраза скопирована в буфер" : "Не удалось скопировать фразу", ok ? "success" : "error");
  };

  const handleAddQuery = async (query: string) => {
    const key = query.trim().toLowerCase();
    if (!key || normalizedExisting.has(key) || savingQueryKey) return;
    setSavingQueryKey(key);
    try {
      await onAddQueryToProfile(query.trim());
    } finally {
      setSavingQueryKey(null);
    }
  };

  const phrasingsCount = data?.suggested_honest_phrasing.length ?? 0;
  const secondTabCount =
    (data?.missing_skills.length ?? 0) + (data?.query_suggestions.length ?? 0);

  return (
    <div
      data-testid="modal-resume-recommendations"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Как усилить резюме под рынок"
        className="w-full max-w-[740px] max-h-[84vh] rounded-2xl border flex flex-col overflow-hidden"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-strong)",
          boxShadow: "var(--shadow-popover)",
        }}
      >
        {/* Закреплённая шапка */}
        <div
          className="px-6 py-4 border-b flex items-start justify-between gap-4 shrink-0"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="min-w-0">
            <h3 className="text-[17px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Как усилить резюме под рынок
            </h3>
            <p className="text-[13px] mt-0.5 truncate" style={{ color: "var(--text-secondary)" }}>
              Честные правки и запросы по реальным вакансиям для профиля «{profileName}»
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              data-testid="btn-refresh-recommendations"
              onClick={() => void loadRecommendations(true)}
              disabled={loading}
              className="btn-outline h-8 px-2.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5"
              title="Обновить рекомендации"
            >
              <RefreshCw size={13} strokeWidth={1.9} className={loading ? "animate-spin" : ""} />
              <span>Обновить</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
              style={{ color: "var(--text-muted)" }}
              aria-label="Закрыть окно"
            >
              <X size={17} strokeWidth={2} />
            </button>
          </div>
        </div>

        {/* Закреплённая панель 2 сегментированных вкладок */}
        <div
          className="px-6 py-3 border-b shrink-0"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div
            className="grid grid-cols-2 gap-1 p-1 rounded-xl border"
            style={{
              backgroundColor: "var(--bg-subtle)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <button
              type="button"
              data-rec-tab="phrasing"
              onClick={() => setTab("phrasing")}
              className="h-8.5 px-3 rounded-lg text-[13.5px] font-medium transition-all tabular-nums whitespace-nowrap"
              style={
                tab === "phrasing"
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              Формулировки для резюме{!loading && data ? ` (${phrasingsCount})` : ""}
            </button>
            <button
              type="button"
              data-rec-tab="queries"
              onClick={() => setTab("queries")}
              className="h-8.5 px-3 rounded-lg text-[13.5px] font-medium transition-all tabular-nums whitespace-nowrap"
              style={
                tab === "queries"
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              Востребованные навыки и запросы{!loading && data ? ` (${secondTabCount})` : ""}
            </button>
          </div>
        </div>

        {/* Прокручиваемое тело модалки */}
        <div
          data-testid="modal-resume-recommendations-body"
          className="px-6 py-4.5 overflow-y-auto visible-scroll flex-1 min-h-0 space-y-3.5"
        >
          {loading ? (
            <div className="space-y-3 animate-pulse" data-testid="recommendations-loading">
              <div className="flex items-center gap-2 text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
                <Loader2 size={15} strokeWidth={2} className="animate-spin" />
                <span>Сверяю требования рынка с вашим резюме...</span>
              </div>
              {[0, 1, 2].map((idx) => (
                <div
                  key={idx}
                  className="rounded-xl border p-4 space-y-2.5"
                  style={{
                    backgroundColor: "var(--bg-letter)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="h-4 w-48 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                  <div className="h-3.5 w-full rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                  <div className="h-3.5 w-4/5 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
                </div>
              ))}
            </div>
          ) : error ? (
            <div
              className="rounded-xl border p-4 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3"
              style={{
                backgroundColor: "var(--status-danger-bg)",
                borderColor: "var(--status-danger-border)",
                color: "var(--status-danger)",
              }}
            >
              <div className="flex items-start gap-2.5 text-[13.5px]">
                <AlertCircle size={17} strokeWidth={2} className="shrink-0 mt-0.5" />
                <span>{error}</span>
              </div>
              <button
                type="button"
                onClick={() => void loadRecommendations(true)}
                className="btn-outline h-8.5 px-3.5 rounded-lg text-[13px] font-semibold shrink-0"
              >
                Повторить
              </button>
            </div>
          ) : !data ? null : tab === "phrasing" ? (
            <>
              {data.summary && (
                <div
                  className="rounded-xl border px-4 py-3 text-[13.5px] leading-relaxed flex items-start gap-2.5"
                  style={{
                    backgroundColor: "var(--accent-soft)",
                    borderColor: "var(--accent-soft-border)",
                    color: "var(--accent-soft-text)",
                  }}
                >
                  <Sparkles size={15} strokeWidth={2} className="shrink-0 mt-0.5" />
                  <span>{data.summary}</span>
                </div>
              )}

              {data.suggested_honest_phrasing.length === 0 ? (
                <div
                  className="rounded-xl border px-5 py-10 text-center space-y-1.5"
                  style={{
                    backgroundColor: "var(--bg-canvas)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Формулировки пока не сформированы
                  </div>
                  <p className="text-[13px]" style={{ color: "var(--text-muted)" }}>
                    Накопите несколько проверенных вакансий и нажмите «Обновить», чтобы получить точные фразы.
                  </p>
                </div>
              ) : (
                <div className="space-y-3">
                  {data.suggested_honest_phrasing.map((item) => {
                    const isCopied = copiedId === item.id;
                    return (
                      <article
                        key={item.id}
                        data-testid={`phrasing-card-${item.id}`}
                        className="rounded-xl border p-4 space-y-2.5"
                        style={{
                          backgroundColor: "var(--bg-letter)",
                          borderColor: "var(--border-hairline)",
                        }}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <h4 className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                            {item.title}
                          </h4>
                          {item.skill && (
                            <span
                              className="px-2 py-0.5 rounded-md text-[11.5px] font-medium"
                              style={{
                                backgroundColor: "var(--status-mid-bg)",
                                color: "var(--status-mid)",
                              }}
                            >
                              {item.skill}
                            </span>
                          )}
                        </div>

                        <p
                          className="text-[14px] leading-[1.6] whitespace-pre-wrap"
                          style={{ color: "var(--text-primary)" }}
                        >
                          {item.phrase}
                        </p>

                        <div className="pt-1 flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[12.5px] flex-1 min-w-[180px]" style={{ color: "var(--text-muted)" }}>
                            {item.reason || "Честная формулировка без завышения опыта"}
                          </span>
                          <button
                            type="button"
                            data-testid={`btn-copy-phrase-${item.id}`}
                            onClick={() => void handleCopyPhrase(item.id, item.phrase)}
                            className="btn-outline h-8 px-3 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 shrink-0"
                            style={
                              isCopied
                                ? {
                                    backgroundColor: "var(--status-high-bg)",
                                    borderColor: "var(--status-high-border)",
                                    color: "var(--status-high)",
                                  }
                                : undefined
                            }
                          >
                            {isCopied ? (
                              <>
                                <Check size={13} strokeWidth={2.4} />
                                <span>Скопировано</span>
                              </>
                            ) : (
                              <>
                                <Copy size={13} strokeWidth={1.9} />
                                <span>Скопировать фразу</span>
                              </>
                            )}
                          </button>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            <div className="space-y-4">
              {/* Востребованные навыки */}
              {data.missing_skills.length > 0 && (
                <section
                  className="rounded-xl border p-4 space-y-2.5"
                  style={{
                    backgroundColor: "var(--bg-canvas)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Навыки, которые часто запрашивают работодатели
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {data.missing_skills.map((ms) => (
                      <span
                        key={ms.skill}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[12.5px] font-medium tabular-nums"
                        style={{
                          backgroundColor: "var(--status-mid-bg)",
                          borderColor: "var(--status-mid-border)",
                          color: "var(--status-mid)",
                        }}
                        title={ms.note || ms.skill}
                      >
                        <span>{ms.skill}</span>
                        {typeof ms.count === "number" && ms.count > 0 && (
                          <span className="opacity-80">· {ms.count}</span>
                        )}
                      </span>
                    ))}
                  </div>
                </section>
              )}

              {/* Предложенные поисковые запросы */}
              <section
                className="rounded-xl border divide-y overflow-hidden"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                <div
                  className="px-4 py-3 flex items-center justify-between gap-2"
                  style={{ borderColor: "var(--border-hairline)" }}
                >
                  <h4 className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Новые поисковые запросы для площадок
                  </h4>
                  <span className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                    Сохраняются в профиль в 1 клик
                  </span>
                </div>

                {data.query_suggestions.length === 0 ? (
                  <div className="px-4 py-8 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                    Новых предложений по поисковым запросам пока нет.
                  </div>
                ) : (
                  data.query_suggestions.map((qs) => {
                    const key = qs.query.trim().toLowerCase();
                    const alreadyAdded = normalizedExisting.has(key);
                    const isSaving = savingQueryKey === key;
                    return (
                      <div
                        key={qs.query}
                        data-testid={`query-suggestion-${key}`}
                        className="px-4 py-3 flex items-center justify-between gap-3"
                        style={{ borderColor: "var(--border-hairline)" }}
                      >
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="text-[14px] font-medium truncate" style={{ color: "var(--text-primary)" }}>
                            {qs.query}
                          </div>
                          {qs.reason && (
                            <div className="text-[12.5px] leading-snug" style={{ color: "var(--text-muted)" }}>
                              {qs.reason}
                            </div>
                          )}
                        </div>

                        {alreadyAdded ? (
                          <span
                            className="h-8 px-3 rounded-lg border text-[12.5px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                            style={{
                              backgroundColor: "var(--status-high-bg)",
                              borderColor: "var(--status-high-border)",
                              color: "var(--status-high)",
                            }}
                          >
                            <Check size={13} strokeWidth={2.4} />
                            <span>Добавлено</span>
                          </span>
                        ) : (
                          <button
                            type="button"
                            data-testid="btn-add-suggested-query"
                            disabled={Boolean(savingQueryKey)}
                            onClick={() => void handleAddQuery(qs.query)}
                            className="btn-primary h-8 px-3 rounded-lg text-[12.5px] font-semibold inline-flex items-center gap-1 shrink-0 whitespace-nowrap"
                          >
                            {isSaving ? (
                              <Loader2 size={13} strokeWidth={2} className="animate-spin" />
                            ) : (
                              <Plus size={13.5} strokeWidth={2.2} />
                            )}
                            <span>{isSaving ? "Сохраняем..." : "Добавить в профиль"}</span>
                          </button>
                        )}
                      </div>
                    );
                  })
                )}
              </section>
            </div>
          )}
        </div>

        {/* Закреплённый нижний футер */}
        <div
          className="px-6 py-3.5 border-t flex items-center justify-between gap-3 shrink-0"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <span className="text-[12.5px] truncate" style={{ color: "var(--text-muted)" }}>
            Добавленные запросы сразу применяются при следующем поиске
          </span>
          <button
            type="button"
            onClick={onClose}
            className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium shrink-0"
          >
            Закрыть
          </button>
        </div>
      </div>
    </div>
  );
};
