import React, { useEffect, useState } from "react";
import {
  AlertCircle,
  ArrowRight,
  Download,
  ExternalLink,
  Loader2,
  ShieldCheck,
  X,
} from "lucide-react";
import type { UpdateStatusResponse } from "../../api/types";

interface UpdateModalProps {
  status: UpdateStatusResponse;
  onApply: () => Promise<boolean>;
  onDismissVersion: (version: string) => Promise<void>;
  onClose: () => void;
}

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} КБ`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} МБ`;
}

function parseReleaseLines(notes: string): string[] {
  return (notes || "")
    .split(/\r?\n/)
    .map((line) => line.replace(/^#{1,4}\s*/, "").replace(/^[-*]\s+/, "").trim())
    .filter(Boolean)
    .slice(0, 12);
}

export const UpdateModal: React.FC<UpdateModalProps> = ({
  status,
  onApply,
  onDismissVersion,
  onClose,
}) => {
  const [applying, setApplying] = useState(false);
  const [applied, setApplied] = useState(false);
  const [dismissing, setDismissing] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !applying) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, applying]);

  const noteLines = parseReleaseLines(status.release_notes);
  const sizeLabel = formatBytes(status.asset_size);

  const handleApplyClick = async () => {
    setApplying(true);
    setError("");
    try {
      const ok = await onApply();
      if (ok) {
        setApplied(true);
      } else {
        setError("Не удалось запустить обновление. Попробуйте позже или скачайте релиз на GitHub.");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Ошибка при установке обновления");
    } finally {
      setApplying(false);
    }
  };

  const handleSkipClick = async () => {
    setDismissing(true);
    try {
      await onDismissVersion(status.latest_version);
    } finally {
      setDismissing(false);
    }
  };

  return (
    <div
      data-testid="modal-update"
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !applying) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Доступно обновление Отклик"
        className="w-full max-w-[560px] max-h-[86vh] rounded-2xl border flex flex-col overflow-hidden"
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
            <h3
              className="text-[17px] font-semibold flex items-center gap-2"
              style={{ color: "var(--text-primary)" }}
            >
              <Download size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
              <span>Доступно обновление</span>
            </h3>
            <div className="mt-1 flex items-center gap-2 text-[13px] tabular-nums">
              <span style={{ color: "var(--text-muted)" }}>v{status.current_version}</span>
              <ArrowRight size={13} strokeWidth={2} style={{ color: "var(--text-muted)" }} />
              <span className="font-semibold" style={{ color: "var(--accent-soft-text)" }}>
                v{status.latest_version}
              </span>
              {sizeLabel && (
                <span style={{ color: "var(--text-muted)" }}>({sizeLabel})</span>
              )}
            </div>
          </div>
          <button
            type="button"
            disabled={applying}
            onClick={onClose}
            className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] shrink-0"
            style={{ color: "var(--text-muted)" }}
            aria-label="Закрыть окно обновления"
          >
            <X size={17} />
          </button>
        </div>

        {/* Тело */}
        <div className="p-6 space-y-4 overflow-y-auto visible-scroll flex-1 min-h-0">
          {/* Гарантия сохранности данных */}
          <div
            className="rounded-xl border px-3.5 py-3 flex items-start gap-2.5 text-[13px] leading-relaxed"
            style={{
              backgroundColor: "var(--card-pro-bg)",
              borderColor: "var(--card-pro-border)",
              color: "var(--text-primary)",
            }}
          >
            <ShieldCheck
              size={16}
              strokeWidth={2}
              className="shrink-0 mt-0.5"
              style={{ color: "var(--status-high)" }}
            />
            <span>
              Ваши ключи, профиль, резюме и база вакансий сохраняются автоматически (перед обновлением создаётся резервная копия).
            </span>
          </div>

          {/* Список изменений */}
          <div className="space-y-2">
            <div className="text-[12.5px] font-semibold" style={{ color: "var(--text-secondary)" }}>
              Что нового в v{status.latest_version}
            </div>
            <div
              className="rounded-xl border p-3.5 text-[13px] leading-relaxed space-y-1.5 max-h-[220px] overflow-y-auto visible-scroll"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
                color: "var(--text-primary)",
              }}
            >
              {noteLines.length > 0 ? (
                noteLines.map((line, idx) => (
                  <div key={idx} className="flex items-start gap-2">
                    <span
                      className="w-1.5 h-1.5 rounded-full shrink-0 mt-[7px]"
                      style={{ backgroundColor: "var(--accent-primary)" }}
                    />
                    <span>{line}</span>
                  </div>
                ))
              ) : (
                <div style={{ color: "var(--text-muted)" }}>
                  Описание изменений доступно на странице релиза на GitHub.
                </div>
              )}
            </div>
          </div>

          {/* Предупреждение о режиме Git */}
          {!status.can_auto_apply && status.block_reason && (
            <div
              className="rounded-xl border px-3.5 py-3 flex items-start gap-2.5 text-[13px] leading-relaxed"
              style={{
                backgroundColor: "var(--card-caution-bg)",
                borderColor: "var(--card-caution-border)",
                color: "var(--text-primary)",
              }}
            >
              <AlertCircle
                size={16}
                strokeWidth={2}
                className="shrink-0 mt-0.5"
                style={{ color: "var(--status-mid)" }}
              />
              <span>{status.block_reason}</span>
            </div>
          )}

          {/* Сообщение об ошибке */}
          {error && (
            <div
              className="rounded-xl border px-3.5 py-2.5 flex items-start gap-2 text-[13px]"
              style={{
                backgroundColor: "var(--status-danger-bg)",
                borderColor: "var(--status-danger-border)",
                color: "var(--status-danger)",
              }}
            >
              <AlertCircle size={15} strokeWidth={2} className="shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {/* Статус перезапуска */}
          {applied && (
            <div
              className="rounded-xl border px-3.5 py-3 flex items-center gap-2.5 text-[13px] font-medium"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
            >
              <Loader2 size={15} strokeWidth={2.2} className="animate-spin shrink-0" />
              <span>Обновление запущено. Отклик закроется и откроется снова через пару секунд...</span>
            </div>
          )}
        </div>

        {/* Подвал с кнопками */}
        <div
          className="px-6 py-4 border-t flex flex-wrap items-center justify-between gap-2.5 shrink-0"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-studio)",
          }}
        >
          <button
            type="button"
            disabled={applying || dismissing || applied}
            onClick={() => void handleSkipClick()}
            className="text-[12.5px] font-medium hover:underline disabled:opacity-50"
            style={{ color: "var(--text-muted)" }}
          >
            Пропустить эту версию
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={applying || applied}
              onClick={onClose}
              className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium disabled:opacity-50"
            >
              Позже
            </button>

            {status.can_auto_apply ? (
              <button
                type="button"
                data-testid="btn-apply-update"
                disabled={applying || applied}
                onClick={() => void handleApplyClick()}
                className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-2 disabled:opacity-60"
              >
                {applying ? (
                  <>
                    <Loader2 size={14} strokeWidth={2.2} className="animate-spin" />
                    <span>Скачиваем и проверяем...</span>
                  </>
                ) : (
                  <>
                    <Download size={14} strokeWidth={2} />
                    <span>Обновить и перезапустить</span>
                  </>
                )}
              </button>
            ) : (
              <a
                href={status.release_url || "https://github.com/owl-builds/job-radar/releases/latest"}
                target="_blank"
                rel="noopener noreferrer"
                className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-2"
              >
                <ExternalLink size={14} strokeWidth={2} />
                <span>Открыть релиз на GitHub</span>
              </a>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
