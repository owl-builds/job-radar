import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  FilePlus2,
  FileText,
  Loader2,
  Pencil,
  Plus,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  AiTaskSnapshot,
  GenderMode,
  GuiFormState,
  ProfessionDomain,
  TargetLanguage,
  TargetMarket,
} from "../../api/types";

interface ResumeProfileTabProps {
  form: GuiFormState;
  onChangeForm: (next: GuiFormState) => void;
  onCommitImmediate: (next: GuiFormState) => Promise<void>;
  onToggleProfile: (profileId: string, enabled: boolean) => Promise<void>;
  onReloadAll: () => Promise<void>;
  onOpenResumeRecommendations?: () => void;
  onOpenResumeFromScratch?: () => void;
  onBlacklistChanged?: (bl: string[]) => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

type ModalKind =
  | null
  | "role_bio"
  | "contacts"
  | "income_score"
  | "red_flags"
  | "skills"
  | "advanced";

type SkillsModalTab = "hands_on" | "ai_assisted" | "languages";
type AdvancedModalTab = "queries" | "stop_words" | "excluded" | "roles_limits";

const LANGUAGE_DISPLAY_NAMES: Record<string, string> = {
  ru: "Русский",
  russian: "Русский",
  en: "Английский",
  eng: "Английский",
  english: "Английский",
  de: "Немецкий",
  german: "Немецкий",
  fr: "Французский",
  french: "Французский",
  es: "Испанский",
  spanish: "Испанский",
  kz: "Казахский",
  kk: "Казахский",
  kazakh: "Казахский",
  zh: "Китайский",
  cn: "Китайский",
  chinese: "Китайский",
  tr: "Турецкий",
  it: "Итальянский",
  pt: "Португальский",
  ja: "Японский",
  ko: "Корейский",
  pl: "Польский",
  uk: "Украинский",
  ua: "Украинский",
  ar: "Арабский",
};

const CURRENCY_SYMBOL: Record<string, string> = {
  RUB: "₽",
  KZT: "₸",
  USD: "$",
  EUR: "€",
};

function formatLanguageDisplay(codeOrName: string): string {
  const trimmed = String(codeOrName || "").trim();
  const mapped = LANGUAGE_DISPLAY_NAMES[trimmed.toLowerCase()];
  if (mapped) return mapped;
  return trimmed ? trimmed.charAt(0).toUpperCase() + trimmed.slice(1) : trimmed;
}

function formatMoney(amount: number, currency: string): string {
  const spaced = Math.round(amount)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  const sym = CURRENCY_SYMBOL[currency] || currency || "₽";
  return `${spaced} ${sym}`;
}

function cleanPortfolioDisplay(url: string): string {
  return String(url || "")
    .trim()
    .replace(/^https?:\/\//i, "")
    .replace(/\/+$/, "");
}

function formatBioPreview(bio: string): string {
  const flat = String(bio || "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\s+/g, " ")
    .trim();
  if (!flat) return "Краткое описание опыта ещё не заполнено";
  return flat;
}

function formatSalaryExpectationShort(raw: string): string {
  const cleaned = String(raw || "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "";
  const beforeParen = cleaned.split("(")[0]?.trim() || cleaned;
  if (beforeParen.length <= 36) return beforeParen;
  return `${beforeParen.slice(0, 34).trim()}...`;
}

function extractRedFlagPreviewTags(raw: string): {
  tags: string[];
  extraCount: number;
  fallbackText: string;
} {
  const text = String(raw || "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\s+/g, " ")
    .trim();
  if (!text) {
    return { tags: [], extraCount: 0, fallbackText: "Ограничения не заданы" };
  }

  const found: string[] = [];
  const seen = new Set<string>();
  const adjEndRe = /(ой|ей|ого|его|ых|их|ую|юю|ым|им)$/i;

  const addTag = (rawPart: string, fromBez: boolean) => {
    let cleaned = rawPart
      .replace(/^[\s,;:.-]+|[\s,;:.!?-]+$/g, "")
      .replace(/^(и\s+|или\s+|а также\s+)/i, "")
      .replace(/^(постоянн\w+|обязательн\w+|массов\w+|активн\w+|внешн\w+|люб\w+)\s+/i, "")
      .replace(/\s+внутри\s+/gi, " ")
      .replace(/\s+/g, " ")
      .trim();
    if (!cleaned || cleaned.length < 2) return;
    if (cleaned.length > 26) {
      const words = cleaned.split(/\s+/);
      let take = words.slice(0, 2);
      if (words.length >= 3 && adjEndRe.test(take[take.length - 1] || "")) {
        take = words.slice(0, 3);
      }
      cleaned = take.join(" ");
      if (cleaned.length > 30) cleaned = `${cleaned.slice(0, 28).trim()}...`;
    }
    const label = fromBez
      ? `Без ${cleaned.charAt(0).toLowerCase()}${cleaned.slice(1)}`
      : cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
    const key = label.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      found.push(label);
    }
  };

  const negRe =
    /(?:^|[\s.;,!(])(без|исключить|исключая|не\s+рассматриваю|не\s+предлагать|кроме|избегать)\s+([^.!?\n;()]{3,160})/gi;
  let match: RegExpExecArray | null;
  while ((match = negRe.exec(text)) !== null) {
    const keyword = (match[1] || "").toLowerCase();
    const fromBez = keyword === "без" || keyword === "кроме";
    const chunk = match[2] || "";
    const parts = chunk.split(/,\s*|\s+и\s+|\s+или\s+/i);
    for (const part of parts) {
      addTag(part, fromBez);
    }
  }

  if (found.length > 0) {
    const shown: string[] = [];
    let charBudget = 0;
    for (const item of found) {
      if (shown.length >= 3) break;
      if (shown.length >= 2 && charBudget + item.length > 52) break;
      shown.push(item);
      charBudget += item.length;
    }
    let extraCount = Math.max(0, found.length - shown.length);
    if (extraCount === 0 && text.length > 160) {
      extraCount = 1;
    }
    return { tags: shown, extraCount, fallbackText: "" };
  }

  const shortFallback = text.length > 76 ? `${text.slice(0, 74).trim()}...` : text;
  return { tags: [], extraCount: text.length > 76 ? 1 : 0, fallbackText: shortFallback };
}

interface ContractChipDef {
  id: string;
  label: string;
  detectRe: RegExp;
  appendNote: string;
  removeRe: RegExp;
}

const CONTRACT_CHIPS: ContractChipDef[] = [
  {
    id: "gph",
    label: "ГПХ / Самозанятость",
    detectRe: /гпх|самозанят/i,
    appendNote: "Предпочтительное оформление: ГПХ / Самозанятость.",
    removeRe: /\s*Предпочтительное оформление:\s*ГПХ \/ Самозанятость\.?/gi,
  },
  {
    id: "tk",
    label: "ТК РФ",
    detectRe: /\bтк(\s*рф)?\b/i,
    appendNote: "Предпочтительное оформление: ТК РФ.",
    removeRe: /\s*Предпочтительное оформление:\s*ТК РФ\.?/gi,
  },
  {
    id: "ip",
    label: "ИП",
    detectRe: /(?:^|[\s,(/])ип(?:$|[\s,.)/])/i,
    appendNote: "Предпочтительное оформление: ИП.",
    removeRe: /\s*Предпочтительное оформление:\s*ИП\.?/gi,
  },
  {
    id: "parttime",
    label: "Подработка",
    detectRe: /подработк|part[- ]?time|частичн\w+\s+занятост/i,
    appendNote: "Рассматриваю частичную занятость и подработку.",
    removeRe: /\s*Рассматриваю частичную занятость и подработку\.?/gi,
  },
];

const HYBRID_NOTE = "Рассматриваю гибридный формат работы.";
const HYBRID_REMOVE_RE = /\s*Рассматриваю гибридный формат работы\.?/gi;
const OFFICE_NOTE = "Рассматриваю работу в офисе.";
const OFFICE_REMOVE_RE = /\s*Рассматриваю работу в офисе\.?/gi;

interface QuickRedFlagDef {
  label: string;
  appendText: string;
  matchRe: RegExp;
}

const QUICK_RED_FLAG_SUGGESTIONS: QuickRedFlagDef[] = [
  {
    label: "Без холодных продаж",
    appendText: "Без холодных продаж.",
    matchRe: /холодн\w*\s+продаж|активн\w*\s+продаж|продаж/i,
  },
  {
    label: "Без ночных смен",
    appendText: "Без ночных смен.",
    matchRe: /ночн\w*\s+смен|ночн\w*\s+работ/i,
  },
  {
    label: "Без командировок",
    appendText: "Без командировок.",
    matchRe: /командиров/i,
  },
  {
    label: "Без постоянных звонков и камеры",
    appendText: "Без постоянных звонков и камеры.",
    matchRe: /звонк|камер|голосовой\s+техподдерж|созвон/i,
  },
];

/**
 * Автоматически подстраивает высоту textarea под весь текст (без обрезанных последних строк).
 */
interface AutoGrowTextareaProps {
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  autoFocus?: boolean;
  minHeightPx?: number;
  testId?: string;
}

const AutoGrowTextarea: React.FC<AutoGrowTextareaProps> = ({
  value,
  onChange,
  placeholder,
  autoFocus,
  minHeightPx = 160,
  testId,
}) => {
  const ref = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    const nextH = Math.max(minHeightPx, el.scrollHeight + 6);
    el.style.height = `${nextH}px`;
  }, [value, minHeightPx]);

  return (
    <textarea
      ref={ref}
      data-testid={testId}
      autoFocus={autoFocus}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      className="visible-scroll w-full rounded-xl border p-3.5 text-[14px] leading-[1.6] outline-none overflow-y-auto resize-none max-h-[50vh]"
      style={{
        minHeight: `${minHeightPx}px`,
        backgroundColor: "var(--bg-letter)",
        borderColor: "var(--border-hairline)",
      }}
    />
  );
};

/**
 * Чистый список в одной белой карточке с разделителями (divide-y) и inline-редактированием
 * с явными кнопками «Сохранить» и «Отмена».
 */
interface DividerEditableListProps {
  items: string[];
  onChange: (next: string[]) => void;
  emptyText: string;
  listTestId: string;
}

const DividerEditableList: React.FC<DividerEditableListProps> = ({
  items,
  onChange,
  emptyText,
  listTestId,
}) => {
  const [editingIdx, setEditingIdx] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const editRef = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = editRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight + 2}px`;
  }, [editingIdx, editDraft]);

  const startEdit = (idx: number) => {
    setEditingIdx(idx);
    setEditDraft(items[idx] || "");
  };

  const commitEdit = () => {
    if (editingIdx === null) return;
    const val = editDraft.trim();
    if (val) {
      onChange(items.map((it, i) => (i === editingIdx ? val : it)));
    }
    setEditingIdx(null);
    setEditDraft("");
  };

  const cancelEdit = () => {
    setEditingIdx(null);
    setEditDraft("");
  };

  if (items.length === 0) {
    return (
      <div
        className="rounded-xl border px-4 py-8 text-center text-[13.5px]"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          color: "var(--text-muted)",
        }}
      >
        {emptyText}
      </div>
    );
  }

  return (
    <div
      data-testid={listTestId}
      className="rounded-xl border divide-y overflow-hidden"
      style={{
        backgroundColor: "var(--bg-surface)",
        borderColor: "var(--border-hairline)",
      }}
    >
      {items.map((item, idx) => {
        const isEditing = editingIdx === idx;
        return (
          <div
            key={`${idx}-${item}`}
            data-testid={`${listTestId}-row-${idx}`}
            className="px-4 py-3 transition-colors"
            style={{
              backgroundColor: isEditing ? "var(--bg-canvas)" : "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
            }}
          >
            {isEditing ? (
              <div className="space-y-2.5">
                <textarea
                  ref={editRef}
                  autoFocus
                  rows={1}
                  data-testid={`${listTestId}-input-${idx}`}
                  value={editDraft}
                  onChange={(e) => setEditDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      commitEdit();
                    } else if (e.key === "Escape") {
                      e.preventDefault();
                      e.stopPropagation();
                      cancelEdit();
                    }
                  }}
                  className="w-full rounded-lg border px-3 py-2 text-[13.5px] leading-[1.48] outline-none resize-none overflow-hidden"
                  style={{
                    backgroundColor: "var(--bg-letter)",
                    borderColor: "var(--border-focus)",
                    color: "var(--text-primary)",
                  }}
                />
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    data-testid={`${listTestId}-cancel-${idx}`}
                    onClick={cancelEdit}
                    className="btn-outline h-7.5 px-3 rounded-lg text-[12.5px] font-medium"
                  >
                    Отмена
                  </button>
                  <button
                    type="button"
                    data-testid={`${listTestId}-save-${idx}`}
                    onClick={commitEdit}
                    className="btn-primary h-7.5 px-3.5 rounded-lg text-[12.5px] font-semibold"
                  >
                    Сохранить
                  </button>
                </div>
              </div>
            ) : (
              <div className="flex items-start justify-between gap-3">
                <div
                  onClick={() => startEdit(idx)}
                  title="Нажмите, чтобы отредактировать"
                  className="flex-1 min-w-0 text-[13.5px] leading-[1.48] cursor-text select-text"
                  style={{ color: "var(--text-primary)" }}
                >
                  {item}
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    onClick={() => startEdit(idx)}
                    className="p-1.5 rounded-lg opacity-55 hover:opacity-100 hover:bg-[var(--bg-subtle)] transition-opacity"
                    style={{ color: "var(--text-secondary)" }}
                    title="Редактировать"
                    aria-label={`Редактировать: ${item}`}
                  >
                    <Pencil size={13.5} strokeWidth={1.9} />
                  </button>
                  <button
                    type="button"
                    onClick={() => onChange(items.filter((_, i) => i !== idx))}
                    className="p-1.5 rounded-lg opacity-55 hover:opacity-100 hover:bg-[var(--bg-subtle)] transition-opacity"
                    style={{ color: "var(--text-secondary)" }}
                    title="Удалить"
                    aria-label={`Удалить: ${item}`}
                  >
                    <X size={14} strokeWidth={2} />
                  </button>
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

/**
 * Компактные чипы с опциональным поиском (верхняя строка добавления вынесена отдельно).
 */
interface CompactChipsGridProps {
  items: string[];
  onRemove: (item: string) => void;
  tone?: "neutral" | "danger";
  filterQuery?: string;
  emptyText?: string;
}

const CompactChipsGrid: React.FC<CompactChipsGridProps> = ({
  items,
  onRemove,
  tone = "neutral",
  filterQuery = "",
  emptyText = "Список пока пуст",
}) => {
  const q = filterQuery.trim().toLowerCase();
  const filtered = q ? items.filter((it) => it.toLowerCase().includes(q)) : items;

  if (filtered.length === 0) {
    return (
      <div
        className="rounded-xl border px-4 py-6 text-center text-[13px]"
        style={{
          backgroundColor: "var(--bg-canvas)",
          borderColor: "var(--border-hairline)",
          color: "var(--text-muted)",
        }}
      >
        {q ? "По этому фильтру совпадений нет" : emptyText}
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {filtered.map((item) => (
        <span
          key={item}
          className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[12.5px] leading-[1.3] font-medium"
          style={
            tone === "danger"
              ? {
                  backgroundColor: "var(--flag-tag-bg)",
                  borderColor: "var(--flag-tag-border)",
                  color: "var(--flag-tag-text)",
                }
              : {
                  backgroundColor: "var(--bg-subtle)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }
          }
        >
          <span>{item}</span>
          <button
            type="button"
            onClick={() => onRemove(item)}
            className="opacity-65 hover:opacity-100 shrink-0"
            aria-label={`Удалить ${item}`}
          >
            <X size={12} strokeWidth={2.1} />
          </button>
        </span>
      ))}
    </div>
  );
};

interface ProfileModalProps {
  title: string;
  subtitle?: string;
  widthClass?: string;
  testId: string;
  pinnedTop?: React.ReactNode;
  onCancel: () => void;
  onSubmit: () => void;
  children: React.ReactNode;
}

const ProfileModal: React.FC<ProfileModalProps> = ({
  title,
  subtitle,
  widthClass = "max-w-[620px]",
  testId,
  pinnedTop,
  onCancel,
  onSubmit,
  children,
}) => {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onCancel]);

  return (
    <div
      data-testid={testId}
      className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
      style={{ backgroundColor: "var(--backdrop)" }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onCancel();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        className={`w-full ${widthClass} max-h-[86vh] rounded-2xl border shadow-2xl flex flex-col overflow-hidden`}
        style={{
          backgroundColor: "var(--bg-elevated)",
          borderColor: "var(--border-strong)",
        }}
      >
        {/* Закреплённая шапка модалки */}
        <div
          className="px-6 py-4 border-b flex items-start justify-between gap-4 shrink-0"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="min-w-0">
            <h3 className="text-[17px] font-semibold" style={{ color: "var(--text-primary)" }}>
              {title}
            </h3>
            {subtitle && (
              <p className="text-[13px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                {subtitle}
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={onCancel}
            className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] shrink-0"
            style={{ color: "var(--text-muted)" }}
            aria-label="Закрыть окно"
          >
            <X size={17} strokeWidth={2} />
          </button>
        </div>

        {/* Закреплённая зона переключателей и панели добавления (всегда снаружи скролла!) */}
        {pinnedTop && (
          <div
            className="px-6 pt-4 pb-3.5 border-b shrink-0 space-y-3"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
            }}
          >
            {pinnedTop}
          </div>
        )}

        {/* Прокручиваемое тело модалки с явно видимым скроллбаром */}
        <div
          data-testid={`${testId}-body`}
          className="px-6 py-4.5 overflow-y-auto visible-scroll flex-1 min-h-0 space-y-4"
        >
          {children}
        </div>

        {/* Закреплённый нижний футер с кнопками Отмена / Готово */}
        <div
          className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
          style={{
            backgroundColor: "var(--bg-canvas)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <button
            type="button"
            onClick={onCancel}
            className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium"
          >
            Отмена
          </button>
          <button
            type="button"
            data-testid="modal-btn-done"
            onClick={onSubmit}
            className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold"
          >
            Готово
          </button>
        </div>
      </div>
    </div>
  );
};

interface StepCardProps {
  step: number;
  title: string;
  headerAction?: React.ReactNode;
  children: React.ReactNode;
}

const StepCard: React.FC<StepCardProps> = ({ step, title, headerAction, children }) => (
  <section
    className="rounded-2xl border overflow-hidden"
    style={{
      backgroundColor: "var(--bg-surface)",
      borderColor: "var(--border-hairline)",
      boxShadow: "var(--shadow-card)",
    }}
  >
    <div
      className="px-5 py-2.5 border-b flex items-center justify-between gap-3"
      style={{ borderColor: "var(--border-hairline)" }}
    >
      <div className="flex items-center gap-3 min-w-0">
        <span
          className="w-6 h-6 rounded-full text-[12.5px] font-bold inline-flex items-center justify-center shrink-0 tabular-nums"
          style={{
            backgroundColor: "var(--accent-soft)",
            color: "var(--accent-soft-text)",
            border: "1px solid var(--accent-soft-border)",
          }}
        >
          {step}
        </span>
        <h2 className="text-[16px] font-semibold tracking-[-0.01em] truncate" style={{ color: "var(--text-primary)" }}>
          {title}
        </h2>
      </div>
      {headerAction && <div className="shrink-0">{headerAction}</div>}
    </div>
    <div className="divide-y" style={{ borderColor: "var(--border-hairline)" }}>
      {children}
    </div>
  </section>
);

interface SettingRowProps {
  label: string;
  children: React.ReactNode;
  action?: React.ReactNode;
}

const SettingRow: React.FC<SettingRowProps> = ({ label, children, action }) => (
  <div
    className="px-5 py-2 flex flex-col sm:flex-row sm:items-center gap-2.5 sm:gap-5"
    style={{ borderColor: "var(--border-hairline)" }}
  >
    <div
      className="sm:w-[222px] shrink-0 text-[14px] font-medium"
      style={{ color: "var(--text-secondary)" }}
    >
      {label}
    </div>
    <div className="flex-1 min-w-0">{children}</div>
    {action && <div className="shrink-0 sm:self-center flex justify-end">{action}</div>}
  </div>
);

export const ResumeProfileTab: React.FC<ResumeProfileTabProps> = ({
  form,
  onChangeForm,
  onCommitImmediate,
  onToggleProfile,
  onReloadAll,
  onOpenResumeRecommendations,
  onOpenResumeFromScratch,
  onBlacklistChanged,
  onNotify,
}) => {
  const [uploadedName, setUploadedName] = useState<string>("");
  const [resumeTask, setResumeTask] = useState<AiTaskSnapshot | null>(null);
  const [openModal, setOpenModal] = useState<ModalKind>(null);
  const [draft, setDraft] = useState<GuiFormState>(form);
  const [presetLoading, setPresetLoading] = useState(false);
  const [newExcludedCompany, setNewExcludedCompany] = useState("");
  const [blacklistBusy, setBlacklistBusy] = useState(false);

  // Состояние модалки «Навыки и честность»
  const [skillsTab, setSkillsTab] = useState<SkillsModalTab>("hands_on");
  const [newSkillText, setNewSkillText] = useState("");
  const [editingLangKey, setEditingLangKey] = useState<string | null>(null);
  const [editingLangLevel, setEditingLangLevel] = useState("");
  const [newLangName, setNewLangName] = useState("");
  const [newLangLevel, setNewLangLevel] = useState("");

  // Состояние модалки «Поисковые запросы и исключения»
  const [advancedTab, setAdvancedTab] = useState<AdvancedModalTab>("queries");
  const [advancedAddDraft, setAdvancedAddDraft] = useState("");
  const [stopWordsFilter, setStopWordsFilter] = useState("");

  // Состояние для городов офиса в модалке «Доход и порог»
  const [newCityDraft, setNewCityDraft] = useState("");

  const fileRef = useRef<HTMLInputElement>(null);
  const pollRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
    };
  }, []);

  const openEditor = (kind: Exclude<ModalKind, null>) => {
    setDraft({
      ...form,
      queries: [...(form.queries || [])],
      stop_words_title: [...(form.stop_words_title || [])],
      excluded_projects_for_letters: [...(form.excluded_projects_for_letters || [])],
      non_target_roles: [...(form.non_target_roles || [])],
      allowed_office_cities: [...(form.allowed_office_cities || [])],
      languages: { ...(form.languages || {}) },
      skill_tiers: {
        hands_on_experience: [...(form.skill_tiers?.hands_on_experience || [])],
        ai_assisted_stack: [...(form.skill_tiers?.ai_assisted_stack || [])],
        hard_no_claims: [...(form.skill_tiers?.hard_no_claims || [])],
      },
    });
    setSkillsTab("hands_on");
    setNewSkillText("");
    setEditingLangKey(null);
    setEditingLangLevel("");
    setNewLangName("");
    setNewLangLevel("");
    setAdvancedTab("queries");
    setAdvancedAddDraft("");
    setStopWordsFilter("");
    setNewCityDraft("");
    setOpenModal(kind);
  };

  const commitModal = async () => {
    const prevEnabled = form.profile_enabled;
    const nextEnabled = draft.profile_enabled;
    setOpenModal(null);
    await onCommitImmediate(draft);
    if (prevEnabled !== nextEnabled) {
      await onToggleProfile(draft.profile_id, nextEnabled);
    }
  };

  const combinedConditions = `${form.custom_instructions || ""}\n${form.salary_expectation || ""}`;
  const isHybridActive = !form.remote_only && /гибрид/i.test(form.custom_instructions || "");
  const isOfficeActive =
    !form.remote_only && (/\bофис/i.test(form.custom_instructions || "") || !isHybridActive);

  const handleToggleRemote = () => {
    if (form.remote_only) {
      onChangeForm({ ...form, remote_only: false });
    } else {
      const cleaned = String(form.custom_instructions || "")
        .replace(HYBRID_REMOVE_RE, "")
        .replace(OFFICE_REMOVE_RE, "")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
      onChangeForm({ ...form, remote_only: true, custom_instructions: cleaned });
    }
  };

  const handleToggleHybrid = () => {
    const cur = String(form.custom_instructions || "").trim();
    if (isHybridActive) {
      const stripped = cur.replace(HYBRID_REMOVE_RE, "").replace(/\n{3,}/g, "\n\n").trim();
      const stillOffice = /\bофис/i.test(stripped);
      onChangeForm({
        ...form,
        remote_only: !stillOffice,
        custom_instructions: stripped,
      });
    } else {
      const nextText = /гибрид/i.test(cur) ? cur : cur ? `${cur}\n${HYBRID_NOTE}` : HYBRID_NOTE;
      onChangeForm({ ...form, remote_only: false, custom_instructions: nextText });
    }
  };

  const handleToggleOffice = () => {
    const cur = String(form.custom_instructions || "").trim();
    if (isOfficeActive) {
      const stripped = cur.replace(OFFICE_REMOVE_RE, "").replace(/\n{3,}/g, "\n\n").trim();
      const stillHybrid = /гибрид/i.test(stripped);
      onChangeForm({
        ...form,
        remote_only: !stillHybrid,
        custom_instructions: stripped,
      });
    } else {
      const nextText = /\bофис/i.test(cur) ? cur : cur ? `${cur}\n${OFFICE_NOTE}` : OFFICE_NOTE;
      onChangeForm({ ...form, remote_only: false, custom_instructions: nextText });
    }
  };

  const handleToggleContractChip = (chip: ContractChipDef) => {
    const cur = String(form.custom_instructions || "").trim();
    const isActive = chip.detectRe.test(combinedConditions);
    if (isActive) {
      const stripped = cur.replace(chip.removeRe, "").replace(/\n{3,}/g, "\n\n").trim();
      if (stripped !== cur) {
        onChangeForm({ ...form, custom_instructions: stripped });
      } else {
        onNotify(`Условие «${chip.label}» задано в вашем тексте ограничений - поправьте в пункте «Чего избегать»`, "info");
      }
    } else {
      const nextText = cur ? `${cur}\n${chip.appendNote}` : chip.appendNote;
      onChangeForm({ ...form, custom_instructions: nextText });
    }
  };

  const handleUploadResume = async (file: File) => {
    setUploadedName(file.name);
    try {
      const buf = await file.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let bin = "";
      for (let i = 0; i < bytes.length; i += 0x8000) {
        bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      }
      const start = await api.startAiSetup({
        filename: file.name,
        content_b64: btoa(bin),
        custom_instructions: form.custom_instructions,
        language: form.language,
        verify_channels: true,
        form,
      });
      setResumeTask({
        task_id: start.task_id,
        status: "running",
        percent: 12,
        stage: "Читаю резюме и обновляю профиль...",
        steps: [],
        result: null,
        error: "",
      });
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = window.setInterval(async () => {
        try {
          const snap = await api.getAiSetupStatus(start.task_id);
          setResumeTask(snap);
          if (snap.status === "done") {
            if (pollRef.current) window.clearInterval(pollRef.current);
            await onReloadAll();
            onNotify("Профиль обновлён по новому резюме", "success");
          } else if (snap.status === "error") {
            if (pollRef.current) window.clearInterval(pollRef.current);
            onNotify(snap.error || "Ошибка разбора резюме", "error");
          }
        } catch {
          if (pollRef.current) window.clearInterval(pollRef.current);
        }
      }, 900);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка загрузки файла", "error");
    }
  };

  const handleAddSkillToActiveTab = (e: React.FormEvent) => {
    e.preventDefault();
    const val = newSkillText.trim();
    if (!val) return;
    const baseTiers = draft.skill_tiers || {
      hands_on_experience: [],
      ai_assisted_stack: [],
      hard_no_claims: [],
    };
    if (skillsTab === "hands_on") {
      if (!baseTiers.hands_on_experience.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({
          ...draft,
          skill_tiers: { ...baseTiers, hands_on_experience: [...baseTiers.hands_on_experience, val] },
        });
      }
    } else if (skillsTab === "ai_assisted") {
      if (!baseTiers.ai_assisted_stack.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({
          ...draft,
          skill_tiers: { ...baseTiers, ai_assisted_stack: [...baseTiers.ai_assisted_stack, val] },
        });
      }
    }
    setNewSkillText("");
  };

  const handleCommitLangEdit = () => {
    if (!editingLangKey) return;
    const val = editingLangLevel.trim();
    if (val) {
      setDraft((prev) => ({
        ...prev,
        languages: { ...(prev.languages || {}), [editingLangKey]: val },
      }));
    }
    setEditingLangKey(null);
    setEditingLangLevel("");
  };

  const handleDraftAddLanguage = (e: React.FormEvent) => {
    e.preventDefault();
    const k = newLangName.trim();
    const v = newLangLevel.trim();
    if (!k || !v) return;
    setDraft((prev) => ({
      ...prev,
      languages: { ...(prev.languages || {}), [k]: v },
    }));
    setNewLangName("");
    setNewLangLevel("");
  };

  const handleDraftRemoveLanguage = (langKey: string) => {
    if (editingLangKey === langKey) {
      setEditingLangKey(null);
      setEditingLangLevel("");
    }
    setDraft((prev) => {
      const next = { ...(prev.languages || {}) };
      delete next[langKey];
      return { ...prev, languages: next };
    });
  };

  const handleAddAdvancedItem = (e: React.FormEvent) => {
    e.preventDefault();
    const val = advancedAddDraft.trim();
    if (!val) return;
    if (advancedTab === "queries") {
      const cur = draft.queries || [];
      if (!cur.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({ ...draft, queries: [...cur, val] });
      }
    } else if (advancedTab === "stop_words") {
      const cur = draft.stop_words_title || [];
      if (!cur.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({ ...draft, stop_words_title: [...cur, val] });
      }
    } else if (advancedTab === "excluded") {
      const cur = draft.excluded_projects_for_letters || [];
      if (!cur.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({ ...draft, excluded_projects_for_letters: [...cur, val] });
      }
    } else if (advancedTab === "roles_limits") {
      const cur = draft.non_target_roles || [];
      if (!cur.some((x) => x.toLowerCase() === val.toLowerCase())) {
        setDraft({ ...draft, non_target_roles: [...cur, val] });
      }
    }
    setAdvancedAddDraft("");
  };

  const contactsDisplay = useMemo(() => {
    const parts: string[] = [];
    if (form.email?.trim()) parts.push(form.email.trim());
    if (form.telegram_contact?.trim()) parts.push(form.telegram_contact.trim());
    const port = cleanPortfolioDisplay(form.portfolio_url);
    if (port) parts.push(port);
    return parts;
  }, [form.email, form.telegram_contact, form.portfolio_url]);

  const redFlagPreview = useMemo(
    () => extractRedFlagPreviewTags(form.custom_instructions),
    [form.custom_instructions],
  );

  const handsOn = form.skill_tiers?.hands_on_experience ?? [];
  const aiAssisted = form.skill_tiers?.ai_assisted_stack ?? [];
  const languageNames = Object.keys(form.languages || {}).map(formatLanguageDisplay);

  const draftHandsOn = draft.skill_tiers?.hands_on_experience ?? [];
  const draftAiAssisted = draft.skill_tiers?.ai_assisted_stack ?? [];
  const draftLangEntries = Object.entries(draft.languages || {});

  const queriesCount = form.queries?.length ?? 0;
  const stopWordsCount = form.stop_words_title?.length ?? 0;
  const excludedCount = form.excluded_projects_for_letters?.length ?? 0;
  const nonTargetCount = form.non_target_roles?.length ?? 0;

  const shortSalaryText = formatSalaryExpectationShort(form.salary_expectation);

  const handleApplyMarketPreset = async (
    nextMarket: TargetMarket,
    nextLang: TargetLanguage,
    nextDomain: ProfessionDomain,
  ) => {
    setPresetLoading(true);
    const updatedBase: GuiFormState = {
      ...form,
      target_market: nextMarket,
      target_language: nextLang,
      language: nextLang,
      profession_domain: nextDomain,
    };
    onChangeForm(updatedBase);
    try {
      const res = await api.applyMarketPreset({
        target_market: nextMarket,
        target_language: nextLang,
        profession_domain: nextDomain,
        profile_id: form.profile_id,
      });
      if (res.enabled_sources) {
        const nextWithSources: GuiFormState = {
          ...updatedBase,
          enabled_sources: res.enabled_sources,
        };
        onChangeForm(nextWithSources);
        const cnt = Object.values(res.enabled_sources).filter(Boolean).length;
        onNotify(`Набор площадок обновлён под выбранный рынок и сферу (активно: ${cnt})`, "success");
      }
    } catch {
      // Поля рынка/языка/сферы всё равно сохранятся через автосохранение
    } finally {
      setPresetLoading(false);
    }
  };

  const handleAddExcludedCompany = async (e: React.FormEvent) => {
    e.preventDefault();
    const comp = newExcludedCompany.trim();
    if (!comp || blacklistBusy) return;
    setBlacklistBusy(true);
    try {
      const res = await api.updateCompanyBlacklistV4({
        action: "add",
        company: comp,
        profile_id: form.profile_id,
      });
      const nextBl = res.company_blacklist || [...(form.company_blacklist || []), comp];
      onChangeForm({ ...form, company_blacklist: nextBl });
      if (onBlacklistChanged) onBlacklistChanged(nextBl);
      setNewExcludedCompany("");
      onNotify(`Компания «${comp}» исключена из поиска`, "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось исключить компанию", "error");
    } finally {
      setBlacklistBusy(false);
    }
  };

  const handleRemoveExcludedCompany = async (comp: string) => {
    if (blacklistBusy) return;
    setBlacklistBusy(true);
    try {
      const res = await api.updateCompanyBlacklistV4({
        action: "remove",
        company: comp,
        profile_id: form.profile_id,
      });
      const nextBl = res.company_blacklist || (form.company_blacklist || []).filter((x) => x !== comp);
      onChangeForm({ ...form, company_blacklist: nextBl });
      if (onBlacklistChanged) onBlacklistChanged(nextBl);
      onNotify(`Компания «${comp}» убрана из исключений`, "info");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось убрать компанию", "error");
    } finally {
      setBlacklistBusy(false);
    }
  };

  const actionBtnClass =
    "btn-outline h-8.5 min-w-[112px] px-3.5 rounded-lg text-[13px] font-medium inline-flex items-center justify-center whitespace-nowrap";

  const activeMarket: TargetMarket = form.target_market || (form.language === "en" ? "global_en" : "ru");
  const activeDomain: ProfessionDomain = form.profession_domain || "general";
  const activeGender: GenderMode = form.gender_mode || "auto";

  return (
    <div className="space-y-3" data-testid="settings-tab-profile">
      {/* Скрытый input для загрузки резюме */}
      <input
        ref={fileRef}
        type="file"
        accept=".pdf,.docx,.md,.txt"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void handleUploadResume(f);
        }}
      />

      {/* ШАГ 1: Резюме и визитка */}
      <StepCard
        step={1}
        title="Шаг 1. Резюме и визитка"
        headerAction={
          <div className="flex items-center gap-2">
            {onOpenResumeFromScratch && (
              <button
                type="button"
                data-testid="btn-resume-from-scratch"
                onClick={onOpenResumeFromScratch}
                className="btn-outline h-8 px-3 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5 whitespace-nowrap"
              >
                <FilePlus2 size={13.5} strokeWidth={1.9} />
                <span>Создать резюме с нуля</span>
              </button>
            )}
            {onOpenResumeRecommendations && (
              <button
                type="button"
                data-testid="btn-resume-recommendations"
                onClick={onOpenResumeRecommendations}
                className="h-8 px-3 rounded-lg border text-[12.5px] font-semibold inline-flex items-center gap-1.5 transition-opacity hover:opacity-90 whitespace-nowrap"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent-soft-border)",
                  color: "var(--accent-soft-text)",
                }}
              >
                <Sparkles size={13.5} strokeWidth={2} />
                <span>Усилить под рынок</span>
              </button>
            )}
          </div>
        }
      >
        <SettingRow
          label="Файл резюме"
          action={
            <button
              type="button"
              onClick={() => fileRef.current?.click()}
              disabled={resumeTask?.status === "running"}
              className="btn-outline h-8.5 px-3.5 rounded-lg text-[13px] font-medium inline-flex items-center justify-center gap-1.5 whitespace-nowrap"
            >
              {resumeTask?.status === "running" && (
                <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />
              )}
              <span>{resumeTask?.status === "running" ? "Разбираем..." : "Загрузить PDF / DOCX"}</span>
            </button>
          }
        >
          <div className="space-y-1.5">
            <div className="flex items-center gap-2 text-[14px] min-w-0">
              <FileText size={15.5} strokeWidth={1.85} className="shrink-0" style={{ color: "var(--text-secondary)" }} />
              <span className="font-medium shrink-0" style={{ color: "var(--text-primary)" }}>
                {uploadedName || (form.bio?.trim() ? "Резюме подключено" : "Файл не загружен")}
              </span>
              <span className="truncate" style={{ color: "var(--text-muted)" }}>
                {form.bio?.trim()
                  ? "· навыки и опыт синхронизированы"
                  : "· загрузите файл для автозаполнения профиля"}
              </span>
            </div>

            {resumeTask && resumeTask.status === "running" && (
              <div className="space-y-1 pt-0.5 max-w-[380px]">
                <div className="flex items-center justify-between text-[12px]">
                  <span style={{ color: "var(--text-secondary)" }}>{resumeTask.stage}</span>
                  <span className="tabular-nums font-semibold">{resumeTask.percent}%</span>
                </div>
                <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "var(--bg-subtle)" }}>
                  <div
                    className="h-full rounded-full transition-all"
                    style={{ width: `${resumeTask.percent}%`, backgroundColor: "var(--accent-primary)" }}
                  />
                </div>
              </div>
            )}
          </div>
        </SettingRow>

        <SettingRow
          label="Кого ищем и о себе"
          action={
            <button
              type="button"
              data-testid="btn-edit-role-bio"
              onClick={() => openEditor("role_bio")}
              className={actionBtnClass}
            >
              Изменить
            </button>
          }
        >
          <div className="min-w-0 space-y-0.5">
            <div className="text-[14.5px] font-medium truncate" style={{ color: "var(--text-primary)" }}>
              {form.profile_name?.trim() || "Желаемая должность не указана"}
            </div>
            <div className="text-[13px] truncate" style={{ color: "var(--text-muted)" }}>
              {formatBioPreview(form.bio)}
            </div>
          </div>
        </SettingRow>

        <SettingRow
          label="Контакты в письмах"
          action={
            <button
              type="button"
              data-testid="btn-edit-contacts"
              onClick={() => openEditor("contacts")}
              className={actionBtnClass}
            >
              Изменить
            </button>
          }
        >
          {contactsDisplay.length > 0 ? (
            <div
              className="text-[14px] flex flex-wrap items-center gap-x-2 gap-y-0.5"
              style={{ color: "var(--text-primary)" }}
            >
              {contactsDisplay.map((item, idx) => (
                <React.Fragment key={item}>
                  {idx > 0 && <span style={{ color: "var(--text-muted)" }}>·</span>}
                  <span>{item}</span>
                </React.Fragment>
              ))}
            </div>
          ) : (
            <span className="text-[14px]" style={{ color: "var(--text-muted)" }}>
              Контакты не указаны
            </span>
          )}
        </SettingRow>
      </StepCard>

      {/* ШАГ 2: Критерии подбора */}
      <StepCard step={2} title="Шаг 2. Критерии подбора">
        <SettingRow label="Формат работы">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              data-testid="pill-remote-only"
              onClick={handleToggleRemote}
              className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
              style={{
                backgroundColor: form.remote_only ? "var(--accent-soft)" : "var(--bg-subtle)",
                borderColor: form.remote_only ? "var(--accent-soft-border)" : "var(--border-hairline)",
                color: form.remote_only ? "var(--accent-soft-text)" : "var(--text-secondary)",
              }}
            >
              <span>Удалённо</span>
              {form.remote_only && <Check size={13} strokeWidth={2.3} />}
            </button>

            <button
              type="button"
              data-testid="pill-hybrid"
              onClick={handleToggleHybrid}
              className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
              style={{
                backgroundColor: isHybridActive ? "var(--accent-soft)" : "var(--bg-subtle)",
                borderColor: isHybridActive ? "var(--accent-soft-border)" : "var(--border-hairline)",
                color: isHybridActive ? "var(--accent-soft-text)" : "var(--text-secondary)",
              }}
            >
              <span>Гибрид</span>
              {isHybridActive && <Check size={13} strokeWidth={2.3} />}
            </button>

            <button
              type="button"
              data-testid="pill-office"
              onClick={handleToggleOffice}
              className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
              style={{
                backgroundColor: isOfficeActive ? "var(--accent-soft)" : "var(--bg-subtle)",
                borderColor: isOfficeActive ? "var(--accent-soft-border)" : "var(--border-hairline)",
                color: isOfficeActive ? "var(--accent-soft-text)" : "var(--text-secondary)",
              }}
            >
              <span>Офис</span>
              {isOfficeActive && <Check size={13} strokeWidth={2.3} />}
            </button>

            <span className="w-px h-4 mx-1" style={{ backgroundColor: "var(--border-strong)" }} />

            {CONTRACT_CHIPS.map((chip) => {
              const active = chip.detectRe.test(combinedConditions);
              return (
                <button
                  key={chip.id}
                  type="button"
                  onClick={() => handleToggleContractChip(chip)}
                  className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-subtle)",
                    borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                    color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                  }}
                >
                  <span>{chip.label}</span>
                  {active && <Check size={13} strokeWidth={2.3} />}
                </button>
              );
            })}
          </div>
        </SettingRow>

        <SettingRow
          label="Доход и порог совпадения"
          action={
            <button
              type="button"
              data-testid="btn-edit-income"
              onClick={() => openEditor("income_score")}
              className={actionBtnClass}
            >
              Изменить
            </button>
          }
        >
          <div className="flex flex-wrap items-center gap-2">
            {form.min_salary != null && form.min_salary > 0 && (
              <span
                className="inline-flex items-center h-7.5 px-3 rounded-lg border text-[13.5px] font-medium tabular-nums"
                style={{
                  backgroundColor: "var(--bg-subtle)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }}
              >
                от {formatMoney(form.min_salary, form.salary_currency)}
              </span>
            )}

            {shortSalaryText && (
              <span
                className="inline-flex items-center h-7.5 px-3 rounded-lg border text-[13px]"
                style={{
                  backgroundColor: "var(--bg-canvas)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-secondary)",
                }}
                title={form.salary_expectation}
              >
                {shortSalaryText}
              </span>
            )}

            <span
              className="inline-flex items-center h-7.5 px-3 rounded-lg border text-[13px] font-semibold tabular-nums"
              style={{
                backgroundColor: "var(--status-high-bg)",
                borderColor: "var(--status-high-border)",
                color: "var(--status-high)",
              }}
            >
              совпадение от {form.min_score}%
            </span>
          </div>
        </SettingRow>

        <SettingRow label="Рынок, язык и сфера">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: "ru" as const, lang: "ru" as const, label: "РФ (русский)" },
                { id: "cis" as const, lang: "ru" as const, label: "СНГ" },
                { id: "global_en" as const, lang: "en" as const, label: "Международный (EN)" },
              ] as const
            ).map((opt) => {
              const active = activeMarket === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  data-profile-market={opt.id}
                  disabled={presetLoading}
                  onClick={() => void handleApplyMarketPreset(opt.id, opt.lang, activeDomain)}
                  className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-subtle)",
                    borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                    color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                  }}
                >
                  <span>{opt.label}</span>
                  {active && <Check size={13} strokeWidth={2.3} />}
                </button>
              );
            })}

            <span className="w-px h-4 mx-1" style={{ backgroundColor: "var(--border-strong)" }} />

            {(
              [
                { id: "it" as const, label: "IT" },
                { id: "business_ved" as const, label: "Бизнес и ВЭД" },
                { id: "general" as const, label: "Общая" },
                { id: "creative" as const, label: "Креатив" },
              ] as const
            ).map((opt) => {
              const active = activeDomain === opt.id;
              const nextLang: TargetLanguage = activeMarket === "global_en" ? "en" : "ru";
              return (
                <button
                  key={opt.id}
                  type="button"
                  data-profile-domain={opt.id}
                  disabled={presetLoading}
                  onClick={() => void handleApplyMarketPreset(activeMarket, nextLang, opt.id)}
                  className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-subtle)",
                    borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                    color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                  }}
                >
                  <span>{opt.label}</span>
                  {active && <Check size={13} strokeWidth={2.3} />}
                </button>
              );
            })}
            {presetLoading && <Loader2 size={14} className="animate-spin ml-1" style={{ color: "var(--text-muted)" }} />}
          </div>
        </SettingRow>

        <SettingRow label="Род для писем">
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                { id: "auto" as const, label: "Авто (из резюме)" },
                { id: "female" as const, label: "Женский" },
                { id: "male" as const, label: "Мужской" },
                { id: "neutral" as const, label: "Нейтральный" },
              ] as const
            ).map((opt) => {
              const active = activeGender === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  data-profile-gender={opt.id}
                  onClick={() => onChangeForm({ ...form, gender_mode: opt.id })}
                  className="h-8 px-2.5 rounded-lg border text-[13px] font-medium inline-flex items-center gap-1 transition-colors"
                  style={{
                    backgroundColor: active ? "var(--accent-soft)" : "var(--bg-subtle)",
                    borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                    color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                  }}
                >
                  <span>{opt.label}</span>
                  {active && <Check size={13} strokeWidth={2.3} />}
                </button>
              );
            })}
          </div>
        </SettingRow>

        <SettingRow
          label="Чего избегать"
          action={
            <button
              type="button"
              data-testid="btn-edit-red-flags"
              onClick={() => openEditor("red_flags")}
              className={actionBtnClass}
            >
              Изменить
            </button>
          }
        >
          {redFlagPreview.tags.length > 0 ? (
            <div className="flex flex-nowrap items-center gap-1.5 overflow-hidden">
              {redFlagPreview.tags.map((tag) => (
                <span
                  key={tag}
                  className="inline-flex items-center h-7.5 px-2.5 rounded-lg border text-[12.5px] font-medium whitespace-nowrap shrink-0"
                  style={{
                    backgroundColor: "var(--flag-tag-bg)",
                    borderColor: "var(--flag-tag-border)",
                    color: "var(--flag-tag-text)",
                  }}
                >
                  {tag}
                </span>
              ))}
              {redFlagPreview.extraCount > 0 && (
                <span
                  className="inline-flex items-center h-7.5 px-2 rounded-lg border text-[12px] font-medium tabular-nums whitespace-nowrap shrink-0"
                  style={{
                    backgroundColor: "var(--bg-canvas)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--text-secondary)",
                  }}
                >
                  + ещё {redFlagPreview.extraCount}
                </span>
              )}
            </div>
          ) : (
            <span className="text-[13.5px]" style={{ color: "var(--text-secondary)" }}>
              {redFlagPreview.fallbackText}
            </span>
          )}
        </SettingRow>
      </StepCard>

      {/* ШАГ 3: Опыт для писем и тонкая настройка */}
      <StepCard step={3} title="Шаг 3. Опыт для писем и тонкая настройка">
        <SettingRow
          label="Навыки, честность и языки"
          action={
            <button
              type="button"
              data-testid="btn-open-skills-modal"
              onClick={() => openEditor("skills")}
              className={actionBtnClass}
            >
              Настроить
            </button>
          }
        >
          <div
            className="text-[13.5px] flex flex-wrap items-center gap-x-2 gap-y-0.5 tabular-nums"
            style={{ color: "var(--text-primary)" }}
          >
            <span>Основной опыт ({handsOn.length})</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span>Дополнительные навыки ({aiAssisted.length})</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span style={{ color: "var(--text-secondary)" }}>
              Языки: {languageNames.length > 0 ? languageNames.join(", ") : "не указаны"}
            </span>
          </div>
        </SettingRow>

        <SettingRow
          label="Поисковые запросы и исключения"
          action={
            <button
              type="button"
              data-testid="btn-open-advanced-modal"
              onClick={() => openEditor("advanced")}
              className={actionBtnClass}
            >
              Настроить
            </button>
          }
        >
          <div
            className="text-[13.5px] flex flex-wrap items-center gap-x-1.5 gap-y-0.5 tabular-nums"
            style={{ color: "var(--text-secondary)" }}
          >
            <span style={{ color: "var(--text-primary)" }}>Поисковые запросы ({queriesCount})</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span>Стоп-слова ({stopWordsCount})</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span>Скрыто из писем ({excludedCount})</span>
            <span style={{ color: "var(--text-muted)" }}>·</span>
            <span>Смежные роли ({nonTargetCount})</span>
          </div>
        </SettingRow>
        <SettingRow label="Исключённые компании">
          <div className="space-y-2">
            <form onSubmit={handleAddExcludedCompany} className="flex items-center gap-2 max-w-[440px]">
              <input
                value={newExcludedCompany}
                onChange={(e) => setNewExcludedCompany(e.target.value)}
                placeholder="Название компании, которую скрывать навсегда..."
                className="flex-1 h-8.5 px-3 rounded-lg border text-[13px] outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />
              <button
                type="submit"
                disabled={!newExcludedCompany.trim() || blacklistBusy}
                className="btn-outline h-8.5 px-3 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1 shrink-0"
              >
                <Plus size={13} strokeWidth={2.1} />
                <span>Исключить</span>
              </button>
            </form>

            {(form.company_blacklist || []).length > 0 ? (
              <div className="flex flex-wrap items-center gap-1.5" data-testid="profile-excluded-companies">
                {(form.company_blacklist || []).map((comp) => (
                  <span
                    key={comp}
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border text-[12.5px] font-medium"
                    style={{
                      backgroundColor: "var(--flag-tag-bg)",
                      borderColor: "var(--flag-tag-border)",
                      color: "var(--flag-tag-text)",
                    }}
                  >
                    <span>{comp}</span>
                    <button
                      type="button"
                      disabled={blacklistBusy}
                      onClick={() => void handleRemoveExcludedCompany(comp)}
                      className="opacity-70 hover:opacity-100 shrink-0"
                      aria-label={`Убрать ${comp} из исключённых`}
                    >
                      <X size={12} strokeWidth={2.1} />
                    </button>
                  </span>
                ))}
              </div>
            ) : (
              <div className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                Исключённых компаний пока нет. Их также можно скрывать прямо из карточки вакансии.
              </div>
            )}
          </div>
        </SettingRow>
      </StepCard>

      {/* ==================== МОДАЛЬНЫЕ ОКНА РЕДАКТИРОВАНИЯ ==================== */}

      {/* 1. Кого ищем и о себе */}
      {openModal === "role_bio" && (
        <ProfileModal
          testId="modal-role-bio"
          title="Кого ищем и о себе"
          subtitle="Эти данные помогают ИИ точнее оценивать вакансии и представлять вас в письмах"
          widthClass="max-w-[660px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
        >
          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Желаемая должность или направление
            </label>
            <input
              autoFocus
              value={draft.profile_name}
              onChange={(e) => setDraft({ ...draft, profile_name: e.target.value })}
              placeholder="Например: Менеджер проектов, Финансовый аналитик, Дизайнер"
              className="w-full h-10 px-3.5 rounded-xl border text-[14px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Коротко о вашем опыте
            </label>
            <AutoGrowTextarea
              value={draft.bio}
              onChange={(next) => setDraft({ ...draft, bio: next })}
              placeholder="Расскажите коротко о вашем опыте, достижениях, ключевых проектах и сфере работы..."
              minHeightPx={150}
            />
          </div>
        </ProfileModal>
      )}

      {/* 2. Контакты в письмах */}
      {openModal === "contacts" && (
        <ProfileModal
          testId="modal-contacts"
          title="Контакты в письмах"
          subtitle="Добавляются в подпись готовых сопроводительных писем"
          widthClass="max-w-[540px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
        >
          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Email
            </label>
            <input
              autoFocus
              value={draft.email}
              onChange={(e) => setDraft({ ...draft, email: e.target.value })}
              placeholder="name@example.com"
              className="w-full h-10 px-3.5 rounded-xl border text-[14px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Telegram / мессенджер
            </label>
            <input
              value={draft.telegram_contact}
              onChange={(e) => setDraft({ ...draft, telegram_contact: e.target.value })}
              placeholder="@username или ссылка на мессенджер"
              className="w-full h-10 px-3.5 rounded-xl border text-[14px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Портфолио / ссылка на профиль
            </label>
            <input
              value={draft.portfolio_url}
              onChange={(e) => setDraft({ ...draft, portfolio_url: e.target.value })}
              placeholder="https://... (сайт, портфолио, резюме)"
              className="w-full h-10 px-3.5 rounded-xl border text-[14px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>
        </ProfileModal>
      )}

      {/* 3. Доход и порог совпадения */}
      {openModal === "income_score" && (
        <ProfileModal
          testId="modal-income-score"
          title="Доход и порог совпадения"
          subtitle="Вакансии ниже минимальной зарплаты или порога совпадения не будут засорять Входящие"
          widthClass="max-w-[580px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
        >
          <div className="grid grid-cols-1 sm:grid-cols-[1fr_110px] gap-3">
            <div className="space-y-1.5">
              <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Минимальная зарплата
              </label>
              <input
                autoFocus
                type="number"
                value={draft.min_salary ?? ""}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    min_salary: e.target.value.trim() ? Number(e.target.value) : null,
                  })
                }
                placeholder="80000"
                className="w-full h-10 px-3.5 rounded-xl border text-[14px] tabular-nums outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Валюта
              </label>
              <select
                value={draft.salary_currency}
                onChange={(e) => setDraft({ ...draft, salary_currency: e.target.value })}
                className="w-full h-10 px-3 rounded-xl border text-[14px] outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              >
                <option value="RUB">RUB (₽)</option>
                <option value="KZT">KZT (₸)</option>
                <option value="USD">USD ($)</option>
                <option value="EUR">EUR (€)</option>
              </select>
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Пожелания по доходу для писем
            </label>
            <input
              value={draft.salary_expectation}
              onChange={(e) => setDraft({ ...draft, salary_expectation: e.target.value })}
              placeholder="Например: от 120 000 ₽ на руки, гибко по задачам"
              className="w-full h-10 px-3.5 rounded-xl border text-[14px] outline-none"
              style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
            />
          </div>

          <div className="space-y-2 pt-2 border-t" style={{ borderColor: "var(--border-hairline)" }}>
            <div className="flex items-center justify-between gap-3">
              <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Порог совпадения (%)
              </label>
              <span
                className="text-[13px] font-semibold tabular-nums px-2.5 py-0.5 rounded-md"
                style={{
                  backgroundColor: "var(--status-high-bg)",
                  color: "var(--status-high)",
                }}
              >
                Показывать вакансии от {draft.min_score}%
              </span>
            </div>
            <div className="flex items-center gap-3">
              <input
                type="range"
                min={30}
                max={95}
                step={5}
                value={draft.min_score}
                onChange={(e) => setDraft({ ...draft, min_score: Number(e.target.value) || 0 })}
                className="flex-1 accent-[var(--accent-primary)]"
              />
              <input
                type="number"
                min={0}
                max={100}
                value={draft.min_score}
                onChange={(e) => setDraft({ ...draft, min_score: Number(e.target.value) || 0 })}
                className="w-20 h-9 px-2.5 rounded-xl border text-[14px] text-center tabular-nums outline-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />
            </div>
          </div>

          {!draft.remote_only && (
            <div className="space-y-2 pt-2 border-t" style={{ borderColor: "var(--border-hairline)" }}>
              <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Подходящие города для офиса или гибрида
              </label>
              <div className="flex gap-2">
                <input
                  value={newCityDraft}
                  onChange={(e) => setNewCityDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      const val = newCityDraft.trim();
                      if (val && !(draft.allowed_office_cities || []).includes(val)) {
                        setDraft({ ...draft, allowed_office_cities: [...(draft.allowed_office_cities || []), val] });
                      }
                      setNewCityDraft("");
                    }
                  }}
                  placeholder="Москва, Алматы..."
                  className="flex-1 h-9 px-3 rounded-xl border text-[13.5px] outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
                <button
                  type="button"
                  onClick={() => {
                    const val = newCityDraft.trim();
                    if (val && !(draft.allowed_office_cities || []).includes(val)) {
                      setDraft({ ...draft, allowed_office_cities: [...(draft.allowed_office_cities || []), val] });
                    }
                    setNewCityDraft("");
                  }}
                  className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium"
                >
                  Добавить
                </button>
              </div>
              <CompactChipsGrid
                items={draft.allowed_office_cities || []}
                onRemove={(city) =>
                  setDraft({
                    ...draft,
                    allowed_office_cities: (draft.allowed_office_cities || []).filter((c) => c !== city),
                  })
                }
                emptyText="Города пока не указаны"
              />
            </div>
          )}
        </ProfileModal>
      )}

      {/* 4. Личные условия и красные флаги */}
      {openModal === "red_flags" && (
        <ProfileModal
          testId="modal-red-flags"
          title="Личные условия и красные флаги"
          subtitle="Укажите любые ограничения, график и условия, которые ИИ обязан учитывать при оценке вакансий"
          widthClass="max-w-[680px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
        >
          <div className="space-y-1.5">
            <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Чего избегать и что важно в условиях работы
            </label>
            <AutoGrowTextarea
              testId="textarea-red-flags"
              autoFocus
              value={draft.custom_instructions}
              onChange={(next) => setDraft({ ...draft, custom_instructions: next })}
              placeholder="Например: без ночных смен, без командировок, без холодных продаж, удобный часовой пояс..."
              minHeightPx={170}
            />
          </div>

          <div className="space-y-2">
            <div className="text-[12.5px] font-medium" style={{ color: "var(--text-muted)" }}>
              Быстрые ограничения:
            </div>
            <div className="flex flex-wrap gap-2">
              {QUICK_RED_FLAG_SUGGESTIONS.map((item) => {
                const alreadyAdded = item.matchRe.test(draft.custom_instructions || "");
                return (
                  <button
                    key={item.label}
                    type="button"
                    disabled={alreadyAdded}
                    onClick={() => {
                      const cur = String(draft.custom_instructions || "").trim();
                      setDraft({
                        ...draft,
                        custom_instructions: cur ? `${cur}\n${item.appendText}` : item.appendText,
                      });
                    }}
                    className="h-8 px-3 rounded-lg border text-[12.5px] font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-100 disabled:cursor-default"
                    style={
                      alreadyAdded
                        ? {
                            backgroundColor: "var(--status-high-bg)",
                            borderColor: "var(--status-high-border)",
                            color: "var(--status-high)",
                          }
                        : {
                            backgroundColor: "var(--bg-surface)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--text-secondary)",
                          }
                    }
                  >
                    {alreadyAdded ? (
                      <>
                        <Check size={12.5} strokeWidth={2.4} />
                        <span>{item.label} · Добавлено</span>
                      </>
                    ) : (
                      <>
                        <Plus size={12.5} strokeWidth={2} />
                        <span>{item.label}</span>
                      </>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        </ProfileModal>
      )}

      {/* 5. Модалка «Навыки и честность в письмах» с 3 сегментированными вкладками и фиксированной панелью добавления */}
      {openModal === "skills" && (
        <ProfileModal
          testId="modal-skills"
          title="Навыки и честность в письмах"
          subtitle="Нажмите на любой пункт, чтобы отредактировать его прямо в списке"
          widthClass="max-w-[780px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
          pinnedTop={
            <>
              {/* 3 чистые сегментированные вкладки со счётчиками */}
              <div
                className="flex flex-wrap items-center gap-1 p-1 rounded-xl border"
                style={{
                  backgroundColor: "var(--bg-subtle)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                {(
                  [
                    { id: "hands_on", label: `Основной опыт (${draftHandsOn.length})` },
                    { id: "ai_assisted", label: `Смежные навыки (${draftAiAssisted.length})` },
                    { id: "languages", label: `Языки (${draftLangEntries.length})` },
                  ] as { id: SkillsModalTab; label: string }[]
                ).map((t) => {
                  const active = skillsTab === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      data-skills-tab={t.id}
                      onClick={() => {
                        setSkillsTab(t.id);
                        setNewSkillText("");
                        setEditingLangKey(null);
                      }}
                      className="flex-1 min-w-[160px] h-8.5 px-3 rounded-lg text-[13.5px] font-medium transition-all tabular-nums"
                      style={
                        active
                          ? {
                              backgroundColor: "var(--bg-surface)",
                              color: "var(--accent-soft-text)",
                              boxShadow: "var(--shadow-card)",
                              fontWeight: 600,
                            }
                          : {
                              color: "var(--text-secondary)",
                            }
                      }
                    >
                      {t.label}
                    </button>
                  );
                })}
              </div>

              {/* Подпись + однострочная фиксированная панель добавления сверху */}
              {skillsTab === "hands_on" && (
                <div className="space-y-2">
                  <div className="text-[12.5px]" style={{ color: "var(--text-secondary)" }}>
                    То, чем вы владеете уверенно на практике
                  </div>
                  <form onSubmit={handleAddSkillToActiveTab} className="flex items-center gap-2">
                    <input
                      value={newSkillText}
                      onChange={(e) => setNewSkillText(e.target.value)}
                      placeholder="Добавить сильную сторону или практический опыт..."
                      className="flex-1 h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                    />
                    <button
                      type="submit"
                      disabled={!newSkillText.trim()}
                      className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                    >
                      <Plus size={14} strokeWidth={2.2} />
                      <span>Добавить</span>
                    </button>
                  </form>
                </div>
              )}

              {skillsTab === "ai_assisted" && (
                <div className="space-y-2">
                  <div className="text-[12.5px]" style={{ color: "var(--text-secondary)" }}>
                    Знакомы базово или используете с инструментами: ИИ упомянет честно и не завысит стаж
                  </div>
                  <form onSubmit={handleAddSkillToActiveTab} className="flex items-center gap-2">
                    <input
                      value={newSkillText}
                      onChange={(e) => setNewSkillText(e.target.value)}
                      placeholder="Добавить смежный или прикладной навык..."
                      className="flex-1 h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                    />
                    <button
                      type="submit"
                      disabled={!newSkillText.trim()}
                      className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                    >
                      <Plus size={14} strokeWidth={2.2} />
                      <span>Добавить</span>
                    </button>
                  </form>
                </div>
              )}

              {skillsTab === "languages" && (
                <div className="space-y-2">
                  <div className="text-[12.5px]" style={{ color: "var(--text-secondary)" }}>
                    Языки: уровень владения, который ИИ честно указывает в откликах
                  </div>
                  <form onSubmit={handleDraftAddLanguage} className="flex flex-wrap sm:flex-nowrap items-center gap-2">
                    <input
                      value={newLangName}
                      onChange={(e) => setNewLangName(e.target.value)}
                      placeholder="Язык (например: Немецкий)"
                      className="w-full sm:w-48 h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                    />
                    <input
                      value={newLangLevel}
                      onChange={(e) => setNewLangLevel(e.target.value)}
                      placeholder="Уровень (например: B1 - рабочая переписка)"
                      className="flex-1 min-w-0 h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                      style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                    />
                    <button
                      type="submit"
                      disabled={!newLangName.trim() || !newLangLevel.trim()}
                      className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                    >
                      <Plus size={14} strokeWidth={2.2} />
                      <span>Добавить</span>
                    </button>
                  </form>
                </div>
              )}
            </>
          }
        >
          {skillsTab === "hands_on" && (
            <DividerEditableList
              listTestId="skills-hands-on"
              items={draftHandsOn}
              emptyText="Добавьте сверху 2-5 пунктов вашего уверенного опыта."
              onChange={(next) =>
                setDraft({
                  ...draft,
                  skill_tiers: {
                    ...(draft.skill_tiers || { hands_on_experience: [], ai_assisted_stack: [], hard_no_claims: [] }),
                    hands_on_experience: next,
                  },
                })
              }
            />
          )}

          {skillsTab === "ai_assisted" && (
            <DividerEditableList
              listTestId="skills-ai-assisted"
              items={draftAiAssisted}
              emptyText="Добавьте сверху смежные или прикладные навыки, которые ИИ должен описывать без преувеличения."
              onChange={(next) =>
                setDraft({
                  ...draft,
                  skill_tiers: {
                    ...(draft.skill_tiers || { hands_on_experience: [], ai_assisted_stack: [], hard_no_claims: [] }),
                    ai_assisted_stack: next,
                  },
                })
              }
            />
          )}

          {skillsTab === "languages" && (
            draftLangEntries.length === 0 ? (
              <div
                className="rounded-xl border px-4 py-8 text-center text-[13.5px]"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-muted)",
                }}
              >
                Языки пока не добавлены. Укажите их в строке выше.
              </div>
            ) : (
              <div
                className="rounded-xl border divide-y overflow-hidden"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                {draftLangEntries.map(([langKey, level]) => {
                  const isEditingLang = editingLangKey === langKey;
                  const cleanLevel = String(level || "").replace(/[\u2013\u2014]/g, "-");
                  return (
                    <div
                      key={langKey}
                      data-testid={`lang-row-${langKey}`}
                      className="px-4 py-3 transition-colors"
                      style={{
                        backgroundColor: isEditingLang ? "var(--bg-canvas)" : "var(--bg-surface)",
                        borderColor: "var(--border-hairline)",
                      }}
                    >
                      {isEditingLang ? (
                        <div className="space-y-2.5">
                          <div className="flex items-center gap-3">
                            <span
                              className="text-[13.5px] font-semibold w-[124px] shrink-0"
                              style={{ color: "var(--text-primary)" }}
                            >
                              {formatLanguageDisplay(langKey)}
                            </span>
                            <input
                              autoFocus
                              data-testid={`lang-input-${langKey}`}
                              value={editingLangLevel}
                              onChange={(e) => setEditingLangLevel(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter") {
                                  e.preventDefault();
                                  handleCommitLangEdit();
                                } else if (e.key === "Escape") {
                                  e.preventDefault();
                                  e.stopPropagation();
                                  setEditingLangKey(null);
                                  setEditingLangLevel("");
                                }
                              }}
                              className="flex-1 min-w-0 h-9 px-3 rounded-lg border text-[13.5px] outline-none"
                              style={{
                                backgroundColor: "var(--bg-letter)",
                                borderColor: "var(--border-focus)",
                                color: "var(--text-primary)",
                              }}
                            />
                          </div>
                          <div className="flex items-center justify-end gap-2">
                            <button
                              type="button"
                              onClick={() => {
                                setEditingLangKey(null);
                                setEditingLangLevel("");
                              }}
                              className="btn-outline h-7.5 px-3 rounded-lg text-[12.5px] font-medium"
                            >
                              Отмена
                            </button>
                            <button
                              type="button"
                              data-testid={`lang-save-${langKey}`}
                              onClick={handleCommitLangEdit}
                              className="btn-primary h-7.5 px-3.5 rounded-lg text-[12.5px] font-semibold"
                            >
                              Сохранить
                            </button>
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-center justify-between gap-3">
                          <span
                            className="text-[13.5px] font-semibold w-[124px] shrink-0"
                            style={{ color: "var(--text-primary)" }}
                          >
                            {formatLanguageDisplay(langKey)}
                          </span>
                          <div
                            onClick={() => {
                              setEditingLangKey(langKey);
                              setEditingLangLevel(cleanLevel);
                            }}
                            title="Нажмите, чтобы изменить уровень"
                            className="flex-1 min-w-0 text-[13.5px] leading-[1.45] cursor-text"
                            style={{ color: "var(--text-secondary)" }}
                          >
                            {cleanLevel}
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            <button
                              type="button"
                              onClick={() => {
                                setEditingLangKey(langKey);
                                setEditingLangLevel(cleanLevel);
                              }}
                              className="p-1.5 rounded-lg opacity-55 hover:opacity-100 hover:bg-[var(--bg-subtle)]"
                              style={{ color: "var(--text-secondary)" }}
                              title="Изменить уровень"
                              aria-label={`Изменить язык ${formatLanguageDisplay(langKey)}`}
                            >
                              <Pencil size={13.5} strokeWidth={1.9} />
                            </button>
                            <button
                              type="button"
                              onClick={() => handleDraftRemoveLanguage(langKey)}
                              className="p-1.5 rounded-lg opacity-55 hover:opacity-100 hover:bg-[var(--bg-subtle)]"
                              style={{ color: "var(--text-secondary)" }}
                              title="Удалить язык"
                              aria-label={`Удалить язык ${formatLanguageDisplay(langKey)}`}
                            >
                              <X size={14} strokeWidth={2} />
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )
          )}
        </ProfileModal>
      )}

      {/* 6. Модалка «Поисковые запросы и исключения» (max-w-[840px], 4 вкладки, 44+ стоп-слова без прокрутки!) */}
      {openModal === "advanced" && (
        <ProfileModal
          testId="modal-advanced"
          title="Поисковые запросы и исключения"
          subtitle="Тонкая настройка сбора вакансий, фильтров заголовков и ограничений для писем"
          widthClass="max-w-[840px]"
          onCancel={() => setOpenModal(null)}
          onSubmit={() => void commitModal()}
          pinnedTop={
            <>
              <div
                className="flex flex-wrap items-center gap-1 p-1 rounded-xl border"
                style={{
                  backgroundColor: "var(--bg-subtle)",
                  borderColor: "var(--border-hairline)",
                }}
              >
                {(
                  [
                    { id: "queries", label: `Запросы (${draft.queries?.length ?? 0})` },
                    { id: "stop_words", label: `Стоп-слова (${draft.stop_words_title?.length ?? 0})` },
                    {
                      id: "excluded",
                      label: `Исключения в письмах (${draft.excluded_projects_for_letters?.length ?? 0})`,
                    },
                    { id: "roles_limits", label: "Смежные роли и лимиты" },
                  ] as { id: AdvancedModalTab; label: string }[]
                ).map((t) => {
                  const active = advancedTab === t.id;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      data-advanced-tab={t.id}
                      onClick={() => {
                        setAdvancedTab(t.id);
                        setAdvancedAddDraft("");
                        setStopWordsFilter("");
                      }}
                      className="h-8.5 px-3 rounded-lg text-[13px] font-medium transition-all tabular-nums"
                      style={
                        active
                          ? {
                              backgroundColor: "var(--bg-surface)",
                              color: "var(--accent-soft-text)",
                              boxShadow: "var(--shadow-card)",
                              fontWeight: 600,
                            }
                          : {
                              color: "var(--text-secondary)",
                            }
                      }
                    >
                      {t.label}
                    </button>
                  );
                })}
              </div>

              {/* Верхняя фиксированная панель добавления (и поиска для Стоп-слов) */}
              <div className="flex flex-wrap sm:flex-nowrap items-center gap-2">
                <form onSubmit={handleAddAdvancedItem} className="flex-1 min-w-[240px] flex items-center gap-2">
                  <input
                    value={advancedAddDraft}
                    onChange={(e) => setAdvancedAddDraft(e.target.value)}
                    placeholder={
                      advancedTab === "queries"
                        ? "Добавить поисковый запрос (например: менеджер проектов)..."
                        : advancedTab === "stop_words"
                          ? "Добавить стоп-слово в заголовке (например: вахта, стажёр)..."
                          : advancedTab === "excluded"
                            ? "Добавить проект, компанию или тему для исключения из писем..."
                            : "Добавить смежную нецелевую роль (понижать в оценке)..."
                    }
                    className="flex-1 h-9 px-3 rounded-xl border text-[13.5px] outline-none"
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                  />
                  <button
                    type="submit"
                    disabled={!advancedAddDraft.trim()}
                    className="btn-primary h-9 px-3.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1 shrink-0"
                  >
                    <Plus size={13.5} strokeWidth={2.2} />
                    <span>Добавить</span>
                  </button>
                </form>

                {advancedTab === "stop_words" && (draft.stop_words_title?.length ?? 0) >= 8 && (
                  <div
                    className="h-9 w-full sm:w-52 px-3 rounded-xl border flex items-center gap-1.5 shrink-0"
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                  >
                    <Search size={13.5} strokeWidth={1.9} style={{ color: "var(--text-muted)" }} />
                    <input
                      value={stopWordsFilter}
                      onChange={(e) => setStopWordsFilter(e.target.value)}
                      placeholder="Найти стоп-слово..."
                      className="flex-1 min-w-0 bg-transparent text-[13px] outline-none"
                    />
                    {stopWordsFilter && (
                      <button
                        type="button"
                        onClick={() => setStopWordsFilter("")}
                        style={{ color: "var(--text-muted)" }}
                        aria-label="Сбросить поиск"
                      >
                        <X size={13} />
                      </button>
                    )}
                  </div>
                )}
              </div>
            </>
          }
        >
          {advancedTab === "queries" && (
            <div className="space-y-2.5">
              <div className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
                Поисковые запросы для площадок: по этим фразам Отклик ищет свежие вакансии.
              </div>
              <CompactChipsGrid
                items={draft.queries || []}
                onRemove={(item) => setDraft({ ...draft, queries: (draft.queries || []).filter((x) => x !== item) })}
                emptyText="Поисковые запросы пока не добавлены"
              />
            </div>
          )}

          {advancedTab === "stop_words" && (
            <div className="space-y-2.5">
              <div className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
                Стоп-слова в заголовках вакансий: отсеиваются сразу, не тратя лимит ИИ.
              </div>
              <CompactChipsGrid
                items={draft.stop_words_title || []}
                tone="danger"
                filterQuery={stopWordsFilter}
                onRemove={(item) =>
                  setDraft({ ...draft, stop_words_title: (draft.stop_words_title || []).filter((x) => x !== item) })
                }
                emptyText="Стоп-слова пока не заданы"
              />
            </div>
          )}

          {advancedTab === "excluded" && (
            <div className="space-y-2.5">
              <div className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
                <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                  Не упоминать в сопроводительных письмах:
                </span>{" "}
                названия прошлых компаний, проектов или тем, которые не нужно включать в текст отклика.
              </div>
              <CompactChipsGrid
                items={draft.excluded_projects_for_letters || []}
                tone="danger"
                onRemove={(item) =>
                  setDraft({
                    ...draft,
                    excluded_projects_for_letters: (draft.excluded_projects_for_letters || []).filter(
                      (x) => x !== item,
                    ),
                  })
                }
                emptyText="Исключения для писем пока не заданы"
              />
            </div>
          )}

          {advancedTab === "roles_limits" && (
            <div className="space-y-4">
              <div className="space-y-2.5">
                <div className="text-[13px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Смежные нецелевые роли (понижать в оценке)
                </div>
                <CompactChipsGrid
                  items={draft.non_target_roles || []}
                  onRemove={(item) =>
                    setDraft({
                      ...draft,
                      non_target_roles: (draft.non_target_roles || []).filter((x) => x !== item),
                    })
                  }
                  emptyText="Смежные нецелевые роли пока не заданы"
                />
              </div>

              <div
                className="pt-4 border-t flex flex-wrap items-center justify-between gap-4"
                style={{ borderColor: "var(--border-hairline)" }}
              >
                <div className="flex items-center gap-3">
                  <label className="text-[13.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    Максимум новых вакансий за одну проверку:
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={250}
                    value={draft.max_ai_per_run}
                    onChange={(e) => setDraft({ ...draft, max_ai_per_run: Number(e.target.value) || 20 })}
                    className="w-24 h-9 px-3 rounded-xl border text-[14px] tabular-nums text-center outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>

                <label className="inline-flex items-center gap-2.5 text-[14px] font-medium cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={draft.profile_enabled}
                    onChange={(e) => setDraft({ ...draft, profile_enabled: e.target.checked })}
                    className="w-4 h-4 accent-[var(--accent-primary)] rounded"
                  />
                  <span style={{ color: "var(--text-primary)" }}>Участвует в автопоиске</span>
                </label>
              </div>
            </div>
          )}
        </ProfileModal>
      )}
    </div>
  );
};
