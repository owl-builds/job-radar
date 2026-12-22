import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  Check,
  Copy,
  Download,
  FileText,
  Loader2,
  Printer,
  RefreshCw,
  Sparkles,
  TrendingUp,
  UserCheck,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type { ResumeStudioAuditResponse } from "../../api/types";
import { copyToClipboard } from "../../utils/vacancy";
import { printResumeToPdf, sanitizeMultilineText, sanitizeUiText, saveBase64File } from "../../utils/v4";

interface ResumeRecommendationsModalProps {
  profileId: string;
  profileName: string;
  vacancyId?: number;
  existingQueries?: string[];
  onAddQueryToProfile?: (query: string) => Promise<boolean>;
  onProfileUpdated?: () => Promise<void>;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

export const ResumeRecommendationsModal: React.FC<ResumeRecommendationsModalProps> = ({
  profileId,
  profileName,
  vacancyId,
  onProfileUpdated,
  onClose,
  onNotify,
}) => {
  const [step, setStep] = useState<1 | 2>(1);
  const [audit, setAudit] = useState<ResumeStudioAuditResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  // Выбранные галочками правки (по id)
  const [acceptedIds, setAcceptedIds] = useState<Record<string, boolean>>({});
  const [assembling, setAssembling] = useState(false);

  // Шаг 2: готовое резюме и выгрузка
  const [assembledText, setAssembledText] = useState("");
  const [appliedCount, setAppliedCount] = useState(0);
  const [exportingDocx, setExportingDocx] = useState(false);
  const [applyingProfile, setApplyingProfile] = useState(false);
  const [copiedHh, setCopiedHh] = useState(false);

  const loadAudit = useCallback(async () => {
    setLoading(true);
    setError("");
    setStep(1);
    try {
      const res = await api.auditResumeStudio({
        vacancy_id: vacancyId,
        profile_id: profileId,
      });
      setAudit(res);
      const initialSelected: Record<string, boolean> = {};
      for (const ed of res.edits || []) {
        initialSelected[ed.id] = true;
      }
      setAcceptedIds(initialSelected);
      if (res.base_resume_text) {
        setAssembledText(sanitizeMultilineText(res.base_resume_text));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось провести аудит резюме");
    } finally {
      setLoading(false);
    }
  }, [profileId, vacancyId]);

  useEffect(() => {
    void loadAudit();
  }, [loadAudit]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !assembling && !applyingProfile) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, assembling, applyingProfile]);

  const edits = audit?.edits ?? [];
  const highlightSkills = audit?.highlight_skills ?? [];
  const marketGaps = audit?.market_gaps ?? [];

  const selectedEdits = useMemo(
    () => edits.filter((ed) => acceptedIds[ed.id]),
    [edits, acceptedIds],
  );

  const toggleEdit = (id: string) => {
    setAcceptedIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const selectAllEdits = (checked: boolean) => {
    const next: Record<string, boolean> = {};
    for (const ed of edits) next[ed.id] = checked;
    setAcceptedIds(next);
  };

  const handleAssemble = async () => {
    if (!audit || assembling) return;
    setAssembling(true);
    try {
      const res = await api.assembleResumeStudio({
        base_resume_text: audit.base_resume_text || "",
        accepted_edits: selectedEdits.map((ed) => ({
          id: ed.id,
          before: ed.before,
          after: ed.after,
          section: ed.section,
        })),
      });
      setAssembledText(sanitizeMultilineText(res.assembled_text || audit.base_resume_text || ""));
      setAppliedCount(res.applied_count ?? selectedEdits.length);
      setStep(2);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось собрать обновлённое резюме", "error");
    } finally {
      setAssembling(false);
    }
  };

  const ensureAssembledText = async (): Promise<string> => {
    if (assembledText.trim()) {
      return assembledText.trim();
    }
    if (!audit) return "";
    const res = await api.assembleResumeStudio({
      base_resume_text: audit.base_resume_text || "",
      accepted_edits: selectedEdits.map((ed) => ({
        id: ed.id,
        before: ed.before,
        after: ed.after,
        section: ed.section,
      })),
    });
    const clean = sanitizeMultilineText(res.assembled_text || audit.base_resume_text || "");
    setAssembledText(clean);
    setAppliedCount(res.applied_count ?? selectedEdits.length);
    return clean.trim();
  };

  const handleDownloadDocx = async () => {
    if (exportingDocx) return;
    setExportingDocx(true);
    try {
      const text = await ensureAssembledText();
      if (!text) return;
      const res = await api.exportResumeDocx({
        resume_text: text,
        target_role: profileName || undefined,
      });
      const ok = await saveBase64File(res.filename || "resume.docx", res.content_b64);
      onNotify(
        ok ? `Файл ${res.filename || "resume.docx"} скачан` : "Не удалось сохранить Word-файл",
        ok ? "success" : "error",
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка экспорта в Word (.docx)", "error");
    } finally {
      setExportingDocx(false);
    }
  };

  const handleSavePdf = async () => {
    try {
      const text = await ensureAssembledText();
      if (!text) return;
      printResumeToPdf(text, profileName || "Резюме", "Подготовлено в студии резюме Отклик");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось подготовить PDF", "error");
    }
  };

  const handleCopyForHh = async () => {
    const text = assembledText.trim();
    if (!text) return;
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopiedHh(true);
      window.setTimeout(() => setCopiedHh(false), 1800);
    }
    onNotify(ok ? "Резюме скопировано для hh.ru" : "Не удалось скопировать текст", ok ? "success" : "error");
  };

  const handleApplyToProfile = async () => {
    const text = assembledText.trim();
    if (!text || applyingProfile) return;
    setApplyingProfile(true);
    try {
      await api.applyResumeToProfile({ resume_text: text, profile_id: profileId });
      if (onProfileUpdated) {
        await onProfileUpdated();
      }
      onNotify("Ваш профиль в Отклике обновлён по новому резюме", "success");
      onClose();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось обновить профиль", "error");
    } finally {
      setApplyingProfile(false);
    }
  };

  return (
    <div
      data-testid="modal-resume-recommendations"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !assembling && !applyingProfile) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Студия улучшения резюме"
        className="w-full max-w-[860px] max-h-[88vh] rounded-2xl border flex flex-col overflow-hidden"
        style={{
          backgroundColor: "var(--bg-elevated)",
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
            <h3 className="text-[17px] font-semibold flex items-center gap-2" style={{ color: "var(--text-primary)" }}>
              <Sparkles size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
              <span>Студия резюме: усиление под рынок</span>
            </h3>
            <p className="text-[13px] mt-0.5 truncate" style={{ color: "var(--text-secondary)" }}>
              Профиль «{profileName}»: точечные правки без выдумывания опыта и готовая выгрузка
            </p>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              data-testid="btn-refresh-recommendations"
              onClick={() => void loadAudit()}
              disabled={loading || assembling}
              className="btn-outline h-8 px-2.5 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5"
              title="Пересчитать аудит резюме"
            >
              <RefreshCw size={13} strokeWidth={1.9} className={loading ? "animate-spin" : ""} />
              <span>Обновить</span>
            </button>
            <button
              type="button"
              disabled={assembling || applyingProfile}
              onClick={onClose}
              className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
              style={{ color: "var(--text-muted)" }}
              aria-label="Закрыть окно"
            >
              <X size={17} strokeWidth={2} />
            </button>
          </div>
        </div>

        {/* Закреплённый переключатель 2 шагов */}
        <div
          className="px-6 py-3 border-b shrink-0"
          style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
        >
          <div
            className="grid grid-cols-2 gap-1 p-1 rounded-xl border"
            style={{ backgroundColor: "var(--bg-subtle)", borderColor: "var(--border-hairline)" }}
          >
            <button
              type="button"
              data-studio-step="1"
              onClick={() => setStep(1)}
              className="h-8.5 px-3 rounded-lg text-[13px] font-medium transition-all tabular-nums whitespace-nowrap"
              style={
                step === 1
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              Шаг 1. Аудит и правки{!loading && audit ? ` (${edits.length})` : ""}
            </button>
            <button
              type="button"
              data-studio-step="2"
              disabled={!assembledText.trim() && step === 1}
              onClick={() => {
                if (assembledText.trim()) setStep(2);
              }}
              className="h-8.5 px-3 rounded-lg text-[13px] font-medium transition-all tabular-nums whitespace-nowrap"
              style={
                step === 2
                  ? {
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-soft-text)",
                      boxShadow: "var(--shadow-card)",
                      fontWeight: 600,
                    }
                  : { color: "var(--text-secondary)" }
              }
            >
              Шаг 2. Готовое резюме и выгрузка
            </button>
          </div>
        </div>

        {/* Тело модалки */}
        {step === 1 ? (
          <>
            <div
              data-testid="modal-resume-recommendations-body"
              className="px-6 py-4.5 overflow-y-auto visible-scroll flex-1 min-h-0 space-y-5"
            >
              {loading ? (
                <div className="space-y-3 animate-pulse" data-testid="recommendations-loading">
                  <div className="flex items-center gap-2 text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
                    <Loader2 size={15} strokeWidth={2} className="animate-spin" />
                    <span>Разбираем ваше резюме и сравниваем с требованиями вакансий...</span>
                  </div>
                  {[0, 1, 2].map((idx) => (
                    <div
                      key={idx}
                      className="rounded-xl border p-4 space-y-2.5"
                      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                    >
                      <div className="h-4 w-44 rounded-md" style={{ backgroundColor: "var(--bg-subtle)" }} />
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
                    onClick={() => void loadAudit()}
                    className="btn-outline h-8.5 px-3.5 rounded-lg text-[13px] font-semibold shrink-0"
                  >
                    Повторить
                  </button>
                </div>
              ) : (
                <>
                  {/* Секция 1: Конкретные правки «Было -> Стало» с галочками */}
                  <section className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h4 className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                          1. Конкретные правки (Было -&gt; Стало)
                        </h4>
                        <p className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                          Отметьте галочками формулировки, которые хотите применить к резюме
                        </p>
                      </div>
                      {edits.length > 0 && (
                        <div className="flex items-center gap-3 text-[12.5px] font-medium">
                          <button
                            type="button"
                            onClick={() => selectAllEdits(true)}
                            className="hover:underline"
                            style={{ color: "var(--accent-soft-text)" }}
                          >
                            Выбрать все
                          </button>
                          <button
                            type="button"
                            onClick={() => selectAllEdits(false)}
                            className="hover:underline"
                            style={{ color: "var(--text-muted)" }}
                          >
                            Снять все
                          </button>
                        </div>
                      )}
                    </div>

                    {edits.length === 0 ? (
                      <div
                        className="rounded-xl border px-4 py-6 text-center text-[13.5px]"
                        style={{
                          backgroundColor: "var(--bg-surface)",
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-muted)",
                        }}
                      >
                        Точечных правок пока не предложено. Вы всё равно можете перейти к Шагу 2 и выгрузить базовый текст резюме.
                      </div>
                    ) : (
                      <div className="space-y-2.5">
                        {edits.map((ed) => {
                          const checked = Boolean(acceptedIds[ed.id]);
                          return (
                            <label
                              key={ed.id}
                              data-testid={`resume-edit-card-${ed.id}`}
                              className="block rounded-xl border p-4 space-y-2.5 cursor-pointer transition-colors"
                              style={{
                                backgroundColor: "var(--bg-surface)",
                                borderColor: checked ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              }}
                            >
                              <div className="flex items-center justify-between gap-3">
                                <div className="flex items-center gap-2.5 min-w-0">
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    onChange={() => toggleEdit(ed.id)}
                                    className="w-4 h-4 accent-[var(--accent-primary)] rounded shrink-0"
                                  />
                                  <span
                                    className="px-2 py-0.5 rounded-md text-[11.5px] font-semibold"
                                    style={{
                                      backgroundColor: "var(--accent-soft)",
                                      color: "var(--accent-soft-text)",
                                    }}
                                  >
                                    {sanitizeUiText(ed.section) || "Раздел резюме"}
                                  </span>
                                  {ed.category && (
                                    <span className="text-[12px] truncate" style={{ color: "var(--text-muted)" }}>
                                      {(
                                        {
                                          clarity: "Ясность формулировки",
                                          impact: "Конкретика и результат",
                                          keywords: "Ключевые слова рынка",
                                          structure: "Удобная структура",
                                        } as Record<string, string>
                                      )[ed.category] || sanitizeUiText(ed.category)}
                                    </span>
                                  )}
                                </div>
                                <span
                                  className="text-[12px] font-medium shrink-0"
                                  style={{ color: checked ? "var(--status-high)" : "var(--text-muted)" }}
                                >
                                  {checked ? "Применим" : "Пропустим"}
                                </span>
                              </div>

                              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-[13px] leading-[1.52]">
                                <div
                                  className="rounded-lg border p-3 space-y-1"
                                  style={{
                                    backgroundColor: "var(--bg-canvas)",
                                    borderColor: "var(--border-hairline)",
                                  }}
                                >
                                  <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: "var(--text-muted)" }}>
                                    Было
                                  </div>
                                  <div className="whitespace-pre-wrap" style={{ color: "var(--text-secondary)" }}>
                                    {sanitizeMultilineText(ed.before) || "(нового блока не было в резюме)"}
                                  </div>
                                </div>

                                <div
                                  className="rounded-lg border p-3 space-y-1"
                                  style={{
                                    backgroundColor: "var(--card-pro-bg)",
                                    borderColor: "var(--card-pro-border)",
                                  }}
                                >
                                  <div className="text-[11px] font-semibold uppercase tracking-wide" style={{ color: "var(--status-high)" }}>
                                    Стало
                                  </div>
                                  <div className="whitespace-pre-wrap" style={{ color: "var(--text-primary)" }}>
                                    {sanitizeMultilineText(ed.after)}
                                  </div>
                                </div>
                              </div>

                              {ed.why && (
                                <div className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                                  Зачем: {sanitizeUiText(ed.why)}
                                </div>
                              )}
                            </label>
                          );
                        })}
                      </div>
                    )}
                  </section>

                  {/* Секция 2: Сильные навыки (поднять выше) */}
                  {highlightSkills.length > 0 && (
                    <section className="space-y-2.5">
                      <div className="flex items-center gap-2">
                        <TrendingUp size={15.5} strokeWidth={2} style={{ color: "var(--status-high)" }} />
                        <h4 className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                          2. Сильные навыки (поднять выше)
                        </h4>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {highlightSkills.map((item) => (
                          <div
                            key={item.skill}
                            className="rounded-xl border px-3.5 py-2.5 space-y-1"
                            style={{
                              backgroundColor: "var(--bg-surface)",
                              borderColor: "var(--border-hairline)",
                            }}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                {sanitizeUiText(item.skill)}
                              </span>
                              {item.frequency > 0 && (
                                <span
                                  className="px-2 py-0.5 rounded-md text-[11.5px] font-medium tabular-nums shrink-0"
                                  style={{ backgroundColor: "var(--status-high-bg)", color: "var(--status-high)" }}
                                >
                                  в {item.frequency} вак.
                                </span>
                              )}
                            </div>
                            {item.why && (
                              <div className="text-[12.5px] leading-snug" style={{ color: "var(--text-secondary)" }}>
                                {sanitizeUiText(item.why)}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    </section>
                  )}

                  {/* Секция 3: Пробелы по рынку (справочно) */}
                  {marketGaps.length > 0 && (
                    <section className="space-y-2.5">
                      <div>
                        <h4 className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                          3. Пробелы по рынку (справочно)
                        </h4>
                        <p className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                          Эти требования часто встречаются в вакансиях, но мы не дописываем их без реального опыта
                        </p>
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {marketGaps.map((gap) => (
                          <div
                            key={gap.skill}
                            className="rounded-xl border px-3.5 py-2.5 space-y-1"
                            style={{
                              backgroundColor: "var(--bg-surface)",
                              borderColor: "var(--border-hairline)",
                            }}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                                {sanitizeUiText(gap.skill)}
                              </span>
                              {gap.frequency > 0 && (
                                <span
                                  className="px-2 py-0.5 rounded-md text-[11.5px] font-medium tabular-nums shrink-0"
                                  style={{ backgroundColor: "var(--status-mid-bg)", color: "var(--status-mid)" }}
                                >
                                  в {gap.frequency} вак.
                                </span>
                              )}
                            </div>
                            {gap.note && (
                              <div className="text-[12.5px] leading-snug" style={{ color: "var(--text-secondary)" }}>
                                {sanitizeUiText(gap.note)}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    </section>
                  )}
                </>
              )}
            </div>

            {/* Футер Шага 1 */}
            <div
              className="px-6 py-3.5 border-t flex flex-wrap items-center justify-between gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <span className="text-[12.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                Выбрано правок: {selectedEdits.length} из {edits.length}
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-testid="btn-step1-export-docx"
                  onClick={() => void handleDownloadDocx()}
                  disabled={loading || exportingDocx || !audit}
                  className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {exportingDocx ? (
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  ) : (
                    <Download size={14} strokeWidth={2} />
                  )}
                  <span>Скачать .docx</span>
                </button>
                <button
                  type="button"
                  data-testid="btn-step1-export-pdf"
                  onClick={() => void handleSavePdf()}
                  disabled={loading || !audit}
                  className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  <Printer size={14} strokeWidth={2} />
                  <span>Сохранить PDF</span>
                </button>
                <button
                  type="button"
                  data-testid="btn-assemble-resume"
                  onClick={() => void handleAssemble()}
                  disabled={loading || assembling || !audit}
                  className="btn-primary h-9 px-4.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5"
                >
                  {assembling ? (
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  ) : (
                    <FileText size={14} strokeWidth={2} />
                  )}
                  <span>
                    {assembling
                      ? "Собираем..."
                      : `Собрать резюме (${selectedEdits.length})`}
                  </span>
                  {!assembling && <ArrowRight size={14} strokeWidth={2} />}
                </button>
              </div>
            </div>
          </>
        ) : (
          /* Шаг 2: Готовое резюме и 4 кнопки выгрузки */
          <>
            <div className="px-6 py-4 flex-1 min-h-0 flex flex-col gap-3 overflow-hidden">
              <div
                className="rounded-xl border px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[13px] shrink-0"
                style={{
                  backgroundColor: "var(--status-high-bg)",
                  borderColor: "var(--status-high-border)",
                  color: "var(--status-high)",
                }}
              >
                <span className="font-medium inline-flex items-center gap-1.5">
                  <Check size={14.5} strokeWidth={2.4} />
                  <span>
                    Резюме собрано (применено правок: {appliedCount}). Можно свободно подправить текст ниже.
                  </span>
                </span>
                <button
                  type="button"
                  onClick={() => setStep(1)}
                  className="text-[12.5px] font-semibold hover:underline inline-flex items-center gap-1"
                  style={{ color: "var(--status-high)" }}
                >
                  <ArrowLeft size={13} strokeWidth={2.2} />
                  <span>К списку правок</span>
                </button>
              </div>

              <textarea
                data-testid="assembled-resume-textarea"
                value={assembledText}
                onChange={(e) => setAssembledText(e.target.value)}
                placeholder="Здесь появится текст обновлённого резюме..."
                className="flex-1 min-h-[280px] w-full rounded-xl border p-4 text-[13.5px] leading-[1.62] outline-none resize-none visible-scroll"
                style={{
                  backgroundColor: "var(--bg-letter)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }}
              />
            </div>

            {/* Футер Шага 2: 4 чёткие кнопки */}
            <div
              className="px-6 py-3.5 border-t flex flex-wrap items-center justify-between gap-2 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  data-testid="btn-resume-export-docx"
                  onClick={() => void handleDownloadDocx()}
                  disabled={exportingDocx || !assembledText.trim()}
                  className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {exportingDocx ? (
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                  ) : (
                    <Download size={14} strokeWidth={1.9} />
                  )}
                  <span>Скачать Word (.docx)</span>
                </button>

                <button
                  type="button"
                  data-testid="btn-resume-save-pdf"
                  onClick={handleSavePdf}
                  disabled={!assembledText.trim()}
                  className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  <Printer size={14} strokeWidth={1.9} />
                  <span>Сохранить в PDF</span>
                </button>

                <button
                  type="button"
                  data-testid="btn-resume-copy-hh"
                  onClick={() => void handleCopyForHh()}
                  disabled={!assembledText.trim()}
                  className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {copiedHh ? <Check size={14} strokeWidth={2.4} /> : <Copy size={14} strokeWidth={1.9} />}
                  <span>{copiedHh ? "Скопировано" : "Скопировать для hh.ru"}</span>
                </button>
              </div>

              <button
                type="button"
                data-testid="btn-resume-apply-profile"
                onClick={() => void handleApplyToProfile()}
                disabled={applyingProfile || !assembledText.trim()}
                className="btn-primary h-9.5 px-4.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
              >
                {applyingProfile ? (
                  <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                ) : (
                  <UserCheck size={14} strokeWidth={2} />
                )}
                <span>Обновить мой профиль в Отклике</span>
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
};
