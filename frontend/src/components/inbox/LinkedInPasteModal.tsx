import React, { useEffect, useState } from "react";
import { AlertCircle, ClipboardPaste, Link2, Loader2, Sparkles, X } from "lucide-react";
import { api } from "../../api/client";

interface LinkedInPasteModalProps {
  profileId: string;
  onImported: (vacancyId: number, score: number) => Promise<void> | void;
  onClose: () => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

export const LinkedInPasteModal: React.FC<LinkedInPasteModalProps> = ({
  profileId,
  onImported,
  onClose,
  onNotify,
}) => {
  const [url, setUrl] = useState("");
  const [title, setTitle] = useState("");
  const [company, setCompany] = useState("");
  const [rawText, setRawText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, submitting]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanedText = rawText.trim();
    if (cleanedText.length < 30) {
      setError("Вставьте описание вакансии (минимум пару абзацев, от 30 символов).");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      const res = await api.manualImportVacancy({
        title: title.trim() || undefined,
        company: company.trim() || undefined,
        url: url.trim() || undefined,
        raw_text: cleanedText,
        profile_id: profileId,
      });
      onNotify(
        `Вакансия оценена (${Math.round(res.score || 0)}%) и добавлена во Входящие`,
        "success",
      );
      await onImported(res.vacancy_id, res.score);
      onClose();
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось разобрать и добавить вакансию";
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      data-testid="modal-manual-import"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose();
      }}
    >
      <form
        onSubmit={handleSubmit}
        role="dialog"
        aria-modal="true"
        aria-label="Добавить вакансию вручную"
        className="w-full max-w-[660px] max-h-[86vh] rounded-2xl border flex flex-col overflow-hidden"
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
            <h3 className="text-[17px] font-semibold flex items-center gap-2" style={{ color: "var(--text-primary)" }}>
              <ClipboardPaste size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
              <span>Добавить вакансию вручную</span>
            </h3>
            <p className="text-[13px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
              Вставьте текст с LinkedIn, Telegram или сайта компании: ИИ оценит совпадение и подготовит письмо
            </p>
          </div>
          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] shrink-0"
            style={{ color: "var(--text-muted)" }}
            aria-label="Закрыть"
          >
            <X size={17} />
          </button>
        </div>

        {/* Тело */}
        <div className="p-6 space-y-3.5 overflow-y-auto visible-scroll flex-1 min-h-0">
          <div className="space-y-1">
            <label className="text-[12.5px] font-medium flex items-center gap-1.5" style={{ color: "var(--text-secondary)" }}>
              <Link2 size={13} strokeWidth={1.9} />
              <span>Ссылка на вакансию (необязательно)</span>
            </label>
            <input
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://www.linkedin.com/jobs/view/..."
              className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Должность (если не указать, определит ИИ)
              </label>
              <input
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="Например: Менеджер ВЭД"
                className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />
            </div>

            <div className="space-y-1">
              <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Компания (необязательно)
              </label>
              <input
                value={company}
                onChange={(e) => setCompany(e.target.value)}
                placeholder="Название компании"
                className="w-full h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />
            </div>
          </div>

          <div className="space-y-1">
            <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Текст вакансии (скопируйте целиком со страницы)
            </label>
            <textarea
              autoFocus
              rows={9}
              data-testid="manual-import-raw-text"
              value={rawText}
              onChange={(e) => {
                setRawText(e.target.value);
                if (error) setError("");
              }}
              placeholder="Вставьте полное описание обязанностей, требований и условий с LinkedIn или другого сайта..."
              className="w-full rounded-xl border p-3.5 text-[13.5px] leading-[1.58] outline-none resize-none visible-scroll"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          {error && (
            <div
              className="rounded-xl border px-3.5 py-2.5 text-[13px] flex items-start gap-2"
              style={{
                backgroundColor: "var(--status-danger-bg)",
                borderColor: "var(--status-danger-border)",
                color: "var(--status-danger)",
              }}
            >
              <AlertCircle size={15.5} strokeWidth={2} className="shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}
        </div>

        {/* Футер */}
        <div
          className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
          style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
        >
          <button
            type="button"
            disabled={submitting}
            onClick={onClose}
            className="btn-outline h-9.5 px-4 rounded-xl text-[13.5px] font-medium"
          >
            Отмена
          </button>
          <button
            type="submit"
            data-testid="btn-submit-manual-import"
            disabled={submitting || rawText.trim().length < 20}
            className="btn-primary h-9.5 px-5 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
          >
            {submitting ? (
              <Loader2 size={14.5} strokeWidth={2} className="animate-spin" />
            ) : (
              <Sparkles size={14.5} strokeWidth={2} />
            )}
            <span>{submitting ? "Оцениваем вакансию..." : "Оценить и добавить во Входящие"}</span>
          </button>
        </div>
      </form>
    </div>
  );
};
