import React from "react";
import { AlertCircle, CheckCircle2, Info, RotateCcw, X } from "lucide-react";

export interface SimpleToast {
  id: string;
  message: string;
  tone?: "info" | "success" | "error";
}

export interface UndoSkipState {
  vacancyId: number;
  title: string;
  company: string;
  expiresAt: number;
  reasonApplied?: string;
}

const SKIP_REASONS: { id: string; label: string; ruleHint: string }[] = [
  { id: "role", label: "Не мой профиль", ruleHint: "не подходит профиль роли или задачи" },
  { id: "conditions", label: "Условия и доход", ruleHint: "не подходят условия, зарплата или оформление" },
  { id: "format", label: "График / формат", ruleHint: "не подходит график, офис, командировки или формат общения" },
  { id: "language", label: "Язык", ruleHint: "неподходящее требование по иностранному языку" },
];

interface ToastHostProps {
  toast: SimpleToast | null;
  onDismissToast: () => void;
  undoSkip: UndoSkipState | null;
  onPickSkipReason: (reasonLabel: string, ruleHint: string) => void;
  onUndoSkip: () => void;
  onDismissUndo: () => void;
}

export const ToastHost: React.FC<ToastHostProps> = ({
  toast,
  onDismissToast,
  undoSkip,
  onPickSkipReason,
  onUndoSkip,
  onDismissUndo,
}) => {
  return (
    <>
      {toast && (
        <div className="fixed bottom-6 right-6 z-50 pointer-events-none max-w-[92vw]">
          <div
            data-testid="simple-toast"
            className="pointer-events-auto rounded-xl border px-4 py-2.5 flex items-center gap-2.5 text-[13px] font-medium animate-fade-up"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor:
                toast.tone === "error"
                  ? "var(--status-danger-border)"
                  : toast.tone === "success"
                    ? "var(--status-high-border)"
                    : "var(--border-strong)",
              boxShadow: "var(--shadow-toast)",
              color: "var(--text-primary)",
            }}
          >
            {toast.tone === "error" ? (
              <AlertCircle size={16} strokeWidth={1.9} style={{ color: "var(--status-danger)" }} />
            ) : toast.tone === "success" ? (
              <CheckCircle2 size={16} strokeWidth={1.9} style={{ color: "var(--status-high)" }} />
            ) : (
              <Info size={16} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
            )}
            <span>{toast.message}</span>
            <button
              type="button"
              onClick={onDismissToast}
              className="ml-1 p-0.5 rounded opacity-60 hover:opacity-100"
              aria-label="Закрыть уведомление"
            >
              <X size={14} strokeWidth={1.9} />
            </button>
          </div>
        </div>
      )}

      {undoSkip && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 pointer-events-none px-4 max-w-[96vw]">
          <div
            data-testid="undo-skip-toast"
            className="pointer-events-auto rounded-2xl border px-4 py-3 flex flex-wrap items-center gap-2.5 text-[13px] animate-fade-up"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-strong)",
              boxShadow: "var(--shadow-toast)",
              color: "var(--text-primary)",
            }}
          >
            <span className="font-semibold">Вакансия скрыта</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            {undoSkip.reasonApplied ? (
              <span className="font-medium" style={{ color: "var(--status-high)" }}>
                Причина учтена: {undoSkip.reasonApplied}
              </span>
            ) : (
              <>
                <span style={{ color: "var(--text-secondary)" }}>Причина:</span>
                <div className="flex items-center gap-1.5 flex-wrap">
                  {SKIP_REASONS.map((r) => (
                    <button
                      key={r.id}
                      type="button"
                      onClick={() => onPickSkipReason(r.label, r.ruleHint)}
                      className="h-7 px-2.5 rounded-lg border text-[12px] font-medium transition-colors hover:bg-[var(--bg-hover)]"
                      style={{
                        backgroundColor: "var(--bg-subtle)",
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-primary)",
                      }}
                    >
                      {r.label}
                    </button>
                  ))}
                </div>
              </>
            )}
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <button
              type="button"
              data-testid="undo-skip-btn"
              onClick={onUndoSkip}
              className="h-7 px-3 rounded-lg inline-flex items-center gap-1.5 text-[12.5px] font-semibold transition-colors"
              style={{
                backgroundColor: "var(--accent-soft)",
                color: "var(--accent-soft-text)",
              }}
            >
              <RotateCcw size={13} strokeWidth={2} />
              <span>Отменить</span>
            </button>
            <button
              type="button"
              onClick={onDismissUndo}
              className="p-0.5 rounded opacity-60 hover:opacity-100"
              aria-label="Закрыть панель отмены"
            >
              <X size={14} strokeWidth={1.9} />
            </button>
          </div>
        </div>
      )}
    </>
  );
};
