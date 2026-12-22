import React, { useEffect, useRef, useState } from "react";
import {
  Copy,
  Eye,
  FileText,
  Loader2,
  Mail,
  Plus,
  RefreshCw,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type { AiTaskSnapshot, LearningRule, LearningScope, LetterExample } from "../../api/types";
import { copyToClipboard } from "../../utils/vacancy";

interface AiMemoryTabProps {
  profileId: string;
  minScore: number;
  borderlineCount: number;
  rules: LearningRule[];
  examples: LetterExample[];
  blacklist: string[];
  unreflectedCount: number;
  reflectionThreshold: number;
  onRulesChanged: (rules: LearningRule[]) => void;
  onExamplesChanged: (examples: LetterExample[]) => void;
  onBlacklistChanged: (bl: string[]) => void;
  onReflectionCountChanged: (count: number) => void;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

type MemorySubTab = "rules" | "examples" | "blacklist";

const ORIGIN_META: Record<string, { label: string; tone: "blue" | "neutral" }> = {
  critique: { label: "По вашим правкам", tone: "blue" },
  letter_diff: { label: "Из вашего письма", tone: "neutral" },
  reflection: { label: "Автоматически", tone: "neutral" },
  auto_reflection: { label: "Автоматически", tone: "neutral" },
  manual: { label: "Вручную", tone: "neutral" },
};

export const AiMemoryTab: React.FC<AiMemoryTabProps> = ({
  profileId,
  minScore,
  borderlineCount,
  rules,
  examples,
  blacklist,
  unreflectedCount,
  reflectionThreshold,
  onRulesChanged,
  onExamplesChanged,
  onBlacklistChanged,
  onReflectionCountChanged,
  onNotify,
}) => {
  const [subTab, setSubTab] = useState<MemorySubTab>("rules");

  // Быстрое добавление правила и модалка длинного разбора
  const [newRuleText, setNewRuleText] = useState("");
  const [newRuleScope, setNewRuleScope] = useState<LearningScope>("all");
  const [addingRule, setAddingRule] = useState(false);

  const [critiqueModalOpen, setCritiqueModalOpen] = useState(false);
  const [critiqueText, setCritiqueText] = useState("");
  const [critiqueScope, setCritiqueScope] = useState<LearningScope>("all");

  // Осмысление и переоценка
  const [reflectLoading, setReflectLoading] = useState(false);
  const [rescoreTask, setRescoreTask] = useState<AiTaskSnapshot | null>(null);
  const pollRef = useRef<number | null>(null);

  // Образцы писем и ЧС
  const [viewingExample, setViewingExample] = useState<LetterExample | null>(null);
  const [newBlacklistCompany, setNewBlacklistCompany] = useState("");

  useEffect(() => {
    return () => {
      if (pollRef.current) window.clearInterval(pollRef.current);
    };
  }, []);

  useEffect(() => {
    if (!critiqueModalOpen && !viewingExample) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setCritiqueModalOpen(false);
        setViewingExample(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [critiqueModalOpen, viewingExample]);

  const enabledRulesCount = rules.filter((r) => r.enabled).length;

  const handleAddShortRule = async (e: React.FormEvent) => {
    e.preventDefault();
    const txt = newRuleText.trim();
    if (!txt || addingRule) return;
    setAddingRule(true);
    try {
      const res = await api.addLearningRule({
        profile_id: profileId,
        rule_text: txt,
        scope: newRuleScope,
      });
      onRulesChanged(res.rules || []);
      setNewRuleText("");
      onNotify("Правило сохранено в память ИИ", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка сохранения правила", "error");
    } finally {
      setAddingRule(false);
    }
  };

  const handleSubmitCritique = async (e: React.FormEvent) => {
    e.preventDefault();
    const txt = critiqueText.trim();
    if (!txt || addingRule) return;
    setAddingRule(true);
    try {
      const res = await api.ingestCritique({
        profile_id: profileId,
        critique_text: txt,
        scope: critiqueScope,
      });
      onRulesChanged(res.rules || []);
      setCritiqueText("");
      setCritiqueModalOpen(false);
      onNotify(res.summary || "Разбор от ИИ усвоен", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка разбора текста", "error");
    } finally {
      setAddingRule(false);
    }
  };

  const handleToggleRule = async (rule: LearningRule) => {
    try {
      const res = await api.updateLearningRule({ id: rule.id, enabled: !rule.enabled });
      onRulesChanged(res.rules || []);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка обновления правила", "error");
    }
  };

  const handleDeleteRule = async (ruleId: number) => {
    try {
      const res = await api.deleteLearningRule(ruleId, profileId);
      onRulesChanged(res.rules || []);
      onNotify("Правило удалено", "info");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка удаления правила", "error");
    }
  };

  const handleReflect = async () => {
    if (reflectLoading) return;
    setReflectLoading(true);
    try {
      const res = await api.reflectDecisions(profileId);
      onRulesChanged(res.rules || []);
      onReflectionCountChanged(res.unreflected_feedback_count ?? 0);
      onNotify(res.summary || "История решений осмыслена", "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка осмысления истории", "error");
    } finally {
      setReflectLoading(false);
    }
  };

  const handleStartRescore = async () => {
    if (rescoreTask?.status === "running") return;
    try {
      const start = await api.startRescoreBorderline({
        profile_id: profileId,
        min_border: 35,
        max_border: Math.max(64, minScore - 1),
      });
      setRescoreTask({
        task_id: start.task_id,
        status: "running",
        percent: 5,
        stage: "Запускаю переоценку пограничных вакансий...",
        steps: [],
        result: null,
        error: "",
      });
      if (pollRef.current) window.clearInterval(pollRef.current);
      pollRef.current = window.setInterval(async () => {
        try {
          const snap = await api.getRescoreStatus(start.task_id);
          setRescoreTask(snap);
          if (snap.status === "done") {
            if (pollRef.current) window.clearInterval(pollRef.current);
            onNotify(snap.stage || "Переоценка завершена", "success");
          } else if (snap.status === "error") {
            if (pollRef.current) window.clearInterval(pollRef.current);
            onNotify(snap.error || "Ошибка переоценки", "error");
          }
        } catch {
          if (pollRef.current) window.clearInterval(pollRef.current);
        }
      }, 900);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Не удалось запустить переоценку", "error");
    }
  };

  const handleDeleteExample = async (id: number) => {
    try {
      const res = await api.deleteLetterExample(id, profileId);
      onExamplesChanged(res.letter_examples || []);
      if (viewingExample?.id === id) setViewingExample(null);
      onNotify("Эталонное письмо удалено", "info");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка удаления эталона", "error");
    }
  };

  const handleAddBlacklist = async (e: React.FormEvent) => {
    e.preventDefault();
    const comp = newBlacklistCompany.trim();
    if (!comp) return;
    try {
      const res = await api.updateCompanyBlacklistV4({
        action: "add",
        company: comp,
        profile_id: profileId,
      });
      onBlacklistChanged(res.company_blacklist || []);
      setNewBlacklistCompany("");
      onNotify(`Компания «${comp}» добавлена в чёрный список`, "success");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка добавления в ЧС", "error");
    }
  };

  const handleRemoveBlacklist = async (comp: string) => {
    try {
      const res = await api.updateCompanyBlacklistV4({
        action: "remove",
        company: comp,
        profile_id: profileId,
      });
      onBlacklistChanged(res.company_blacklist || []);
      onNotify(`Компания «${comp}» удалена из чёрного списка`, "info");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка удаления из ЧС", "error");
    }
  };

  return (
    <div className="space-y-4" data-testid="settings-tab-memory">
      {/* Компактная верхняя карточка действий (в едином белом стиле карточек настроек) */}
      <section
        className="rounded-2xl border px-5 py-3.5 space-y-2.5"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div
          className="grid grid-cols-1 lg:grid-cols-2 gap-3.5 lg:gap-0 lg:divide-x"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <div className="flex items-center justify-between gap-3 lg:pr-5">
            <div className="min-w-0">
              <div className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Авто-осмысление решений
              </div>
              <div className="text-[12.5px] tabular-nums" style={{ color: "var(--text-secondary)" }}>
                накоплено {unreflectedCount} из {reflectionThreshold} до автообновления
              </div>
            </div>
            <button
              type="button"
              data-testid="btn-reflect-history"
              onClick={() => void handleReflect()}
              disabled={reflectLoading}
              className="btn-primary h-9 px-3.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
            >
              {reflectLoading ? (
                <Loader2 size={14} strokeWidth={2} className="animate-spin" />
              ) : (
                <RefreshCw size={14} strokeWidth={2} />
              )}
              <span>Осмыслить историю</span>
            </button>
          </div>

          <div
            className="flex items-center justify-between gap-3 lg:pl-5 pt-3 lg:pt-0 border-t lg:border-t-0"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <div className="min-w-0">
              <div className="text-[14.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Переоценка спорных (35-64%)
              </div>
              <div className="text-[12.5px] tabular-nums" style={{ color: "var(--text-secondary)" }}>
                {borderlineCount} вакансий с пограничным баллом
              </div>
            </div>
            <button
              type="button"
              data-testid="btn-rescore-borderline"
              onClick={() => void handleStartRescore()}
              disabled={rescoreTask?.status === "running"}
              className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
            >
              {rescoreTask?.status === "running" && <Loader2 size={14} strokeWidth={2} className="animate-spin" />}
              <span>Переоценить спорные</span>
            </button>
          </div>
        </div>

        {rescoreTask && (
          <div className="pt-2 border-t space-y-1" style={{ borderColor: "var(--border-hairline)" }}>
            <div className="flex items-center justify-between text-[12px]">
              <span
                style={{
                  color:
                    rescoreTask.status === "error"
                      ? "var(--status-danger)"
                      : rescoreTask.status === "done"
                        ? "var(--status-high)"
                        : "var(--text-secondary)",
                }}
              >
                {rescoreTask.stage}
              </span>
              <span className="tabular-nums font-semibold">{rescoreTask.percent}%</span>
            </div>
            <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "var(--bg-subtle)" }}>
              <div
                className="h-full rounded-full transition-all duration-300"
                style={{
                  width: `${rescoreTask.percent}%`,
                  backgroundColor:
                    rescoreTask.status === "error"
                      ? "var(--status-danger)"
                      : rescoreTask.status === "done"
                        ? "var(--status-high-solid)"
                        : "var(--accent-primary)",
                }}
              />
            </div>
          </div>
        )}
      </section>

      {/* Единая карточка с 3 сегментированными подвкладками и внутренним скроллом (0 скролла страницы!) */}
      <section
        className="rounded-2xl border overflow-hidden flex flex-col max-h-[calc(100vh-286px)]"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        {/* Закреплённая шапка карточки: переключатель + строка быстрого добавления */}
        <div
          className="px-5 pt-4 pb-3.5 border-b shrink-0 space-y-3"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div
              className="inline-flex items-center gap-1 p-1 rounded-xl border"
              style={{
                backgroundColor: "var(--bg-subtle)",
                borderColor: "var(--border-hairline)",
              }}
            >
              {(
                [
                  { id: "rules", label: `Правила ИИ (${rules.length})` },
                  { id: "examples", label: `Образцы писем (${examples.length})` },
                  { id: "blacklist", label: `Чёрный список компаний (${blacklist.length})` },
                ] as { id: MemorySubTab; label: string }[]
              ).map((t) => {
                const active = subTab === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    data-memory-tab={t.id}
                    onClick={() => setSubTab(t.id)}
                    className="h-8.5 px-3.5 rounded-lg text-[13.5px] font-medium transition-all tabular-nums whitespace-nowrap"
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

            {subTab === "rules" && (
              <span className="text-[12.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                Выученные правила ИИ · активно {enabledRulesCount} из {rules.length}
              </span>
            )}
          </div>

          {/* Фиксированная верхняя строка быстрого добавления для каждой подвкладки */}
          {subTab === "rules" && (
            <form onSubmit={handleAddShortRule} className="flex flex-wrap sm:flex-nowrap items-center gap-2">
              <input
                value={newRuleText}
                onChange={(e) => setNewRuleText(e.target.value)}
                placeholder="Новое правило: например, не предлагать вакансии с обязательным офисом..."
                className="flex-1 min-w-[240px] h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              />
              <select
                value={newRuleScope}
                onChange={(e) => setNewRuleScope(e.target.value as LearningScope)}
                className="h-9.5 px-3 rounded-xl border text-[13px] shrink-0"
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              >
                <option value="all">Во всём поиске</option>
                <option value="scoring">Оценка вакансий</option>
                <option value="audit">Проверка компаний</option>
                <option value="letter">Тексты писем</option>
              </select>
              <button
                type="submit"
                disabled={!newRuleText.trim() || addingRule}
                className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
              >
                {addingRule ? <Loader2 size={13.5} className="animate-spin" /> : <Plus size={14} strokeWidth={2.2} />}
                <span>Добавить</span>
              </button>
              <button
                type="button"
                data-testid="btn-open-add-rule"
                onClick={() => setCritiqueModalOpen(true)}
                className="btn-outline h-9.5 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
                title="Вставить большой текстовый разбор ошибок для автоматического извлечения правил"
              >
                <FileText size={13.5} strokeWidth={1.85} />
                <span>Разбор текстом</span>
              </button>
            </form>
          )}

          {subTab === "examples" && (
            <div className="text-[13px]" style={{ color: "var(--text-secondary)" }}>
              Эталонные письма вашего стиля. Чтобы добавить новый образец, отредактируйте письмо во Входящих и нажмите «Запомнить мой стиль».
            </div>
          )}

          {subTab === "blacklist" && (
            <form onSubmit={handleAddBlacklist} className="flex items-center gap-2">
              <input
                value={newBlacklistCompany}
                onChange={(e) => setNewBlacklistCompany(e.target.value)}
                placeholder="Название компании, вакансии которой нужно скрывать автоматически..."
                className="flex-1 h-9.5 px-3.5 rounded-xl border text-[13.5px] outline-none"
                style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
              />
              <button
                type="submit"
                disabled={!newBlacklistCompany.trim()}
                className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
              >
                <Plus size={14} strokeWidth={2.2} />
                <span>Добавить</span>
              </button>
            </form>
          )}
        </div>

        {/* Прокручиваемое тело активной подвкладки с явно видимым 8px скроллбаром */}
        <div
          data-testid={`memory-body-${subTab}`}
          className="flex-1 min-h-0 overflow-y-auto visible-scroll"
        >
          {subTab === "rules" && (
            rules.length === 0 ? (
              <div className="px-6 py-12 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                Правил пока нет. Они появляются после отказов с причиной, правок писем или через строку выше.
              </div>
            ) : (
              <div className="divide-y px-5" style={{ borderColor: "var(--border-hairline)" }}>
                {rules.map((rule) => {
                  const origin = ORIGIN_META[rule.origin || "manual"] || {
                    label: "Автоматически",
                    tone: "neutral" as const,
                  };
                  const cleanText = String(rule.rule_text || "").replace(/[\u2013\u2014]/g, "-");
                  return (
                    <div key={rule.id} className="py-2.5 flex items-center gap-3">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={Boolean(rule.enabled)}
                        onClick={() => void handleToggleRule(rule)}
                        className="w-9 h-5 rounded-full p-0.5 transition-colors shrink-0 flex items-center"
                        style={{
                          backgroundColor: rule.enabled ? "var(--accent-primary)" : "var(--border-strong)",
                          justifyContent: rule.enabled ? "flex-end" : "flex-start",
                        }}
                        title={rule.enabled ? "Выключить правило" : "Включить правило"}
                      >
                        <span className="w-4 h-4 rounded-full bg-white shadow-sm block" />
                      </button>

                      <div
                        className="flex-1 min-w-0 text-[13.5px] leading-[1.45]"
                        style={{
                          color: rule.enabled ? "var(--text-primary)" : "var(--text-muted)",
                          textDecoration: rule.enabled ? "none" : "line-through",
                        }}
                      >
                        {cleanText}
                      </div>

                      <span
                        className="px-2.5 py-0.5 rounded-md text-[11.5px] font-medium shrink-0 whitespace-nowrap"
                        style={
                          origin.tone === "blue"
                            ? {
                                backgroundColor: "var(--accent-soft)",
                                color: "var(--accent-soft-text)",
                              }
                            : {
                                backgroundColor: "var(--bg-subtle)",
                                color: "var(--text-secondary)",
                              }
                        }
                      >
                        {origin.label}
                      </span>

                      <button
                        type="button"
                        onClick={() => void handleDeleteRule(rule.id)}
                        className="p-1.5 rounded-lg opacity-55 hover:opacity-100 shrink-0 transition-opacity"
                        style={{ color: "var(--text-muted)" }}
                        title="Удалить правило"
                        aria-label="Удалить правило"
                      >
                        <Trash2 size={14} strokeWidth={1.85} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )
          )}

          {subTab === "examples" && (
            examples.length === 0 ? (
              <div className="px-6 py-12 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                Сохранённых образцов писем пока нет.
              </div>
            ) : (
              <div className="divide-y px-5" style={{ borderColor: "var(--border-hairline)" }}>
                {examples.map((ex) => (
                  <div key={ex.id} className="py-3 flex items-center justify-between gap-4">
                    <div className="flex items-start gap-3 min-w-0 flex-1">
                      <Mail
                        size={16}
                        strokeWidth={1.8}
                        className="shrink-0 mt-0.5"
                        style={{ color: "var(--text-muted)" }}
                      />
                      <div className="min-w-0">
                        <div className="text-[14px] font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                          {ex.company || "Компания"} · {ex.vacancy_title || "Эталонное письмо"}
                        </div>
                        <div className="text-[13px] truncate mt-0.5" style={{ color: "var(--text-muted)" }}>
                          {String(ex.golden_letter || "").replace(/\s+/g, " ").trim()}
                        </div>
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => setViewingExample(ex)}
                        className="btn-outline h-8 px-3 rounded-lg text-[12.5px] font-medium inline-flex items-center gap-1.5"
                      >
                        <Eye size={13.5} strokeWidth={1.85} />
                        <span>Открыть</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleDeleteExample(ex.id)}
                        className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                        style={{ color: "var(--text-muted)" }}
                        title="Удалить образец"
                        aria-label="Удалить образец"
                      >
                        <Trash2 size={14.5} strokeWidth={1.85} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )
          )}

          {subTab === "blacklist" && (
            <div className="p-5">
              {blacklist.length === 0 ? (
                <div className="py-8 text-center text-[13.5px]" style={{ color: "var(--text-muted)" }}>
                  Чёрный список компаний пуст.
                </div>
              ) : (
                <div className="flex flex-wrap gap-2">
                  {blacklist.map((comp) => (
                    <span
                      key={comp}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border text-[13px] font-medium"
                      style={{
                        backgroundColor: "var(--flag-tag-bg)",
                        borderColor: "var(--flag-tag-border)",
                        color: "var(--flag-tag-text)",
                      }}
                    >
                      <span>{comp}</span>
                      <button
                        type="button"
                        onClick={() => void handleRemoveBlacklist(comp)}
                        className="opacity-70 hover:opacity-100"
                        title="Убрать из чёрного списка"
                        aria-label={`Убрать ${comp} из чёрного списка`}
                      >
                        <X size={13} strokeWidth={2.1} />
                      </button>
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Модалка вставки подробного разбора ошибок */}
      {critiqueModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setCritiqueModalOpen(false);
          }}
        >
          <form
            onSubmit={handleSubmitCritique}
            className="w-full max-w-[640px] max-h-[85vh] rounded-2xl border shadow-2xl flex flex-col overflow-hidden"
            style={{ backgroundColor: "var(--bg-elevated)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3 shrink-0"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div>
                <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Разбор ошибок текстом
                </h3>
                <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                  Вставьте подробные замечания - система сама выделит из них короткие правила
                </p>
              </div>
              <button
                type="button"
                onClick={() => setCritiqueModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4 overflow-y-auto visible-scroll flex-1 min-h-0">
              <textarea
                autoFocus
                rows={7}
                value={critiqueText}
                onChange={(e) => setCritiqueText(e.target.value)}
                placeholder="Вставьте разбор вакансии или список пожеланий своими словами..."
                className="w-full rounded-xl border p-3.5 text-[14px] leading-relaxed outline-none resize-none"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              />

              <div className="flex items-center gap-2.5 text-[13px]">
                <span style={{ color: "var(--text-secondary)" }}>Где применять:</span>
                <select
                  value={critiqueScope}
                  onChange={(e) => setCritiqueScope(e.target.value as LearningScope)}
                  className="h-9 px-3 rounded-xl border text-[13px]"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                >
                  <option value="all">Во всём поиске</option>
                  <option value="scoring">В оценке вакансий</option>
                  <option value="audit">В проверке компаний</option>
                  <option value="letter">В текстах писем</option>
                </select>
              </div>
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setCritiqueModalOpen(false)}
                className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium"
              >
                Отмена
              </button>
              <button
                type="submit"
                disabled={!critiqueText.trim() || addingRule}
                className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
              >
                {addingRule && <Loader2 size={14} className="animate-spin" />}
                <span>Запомнить правила</span>
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Модалка просмотра полного текста образца письма */}
      {viewingExample && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setViewingExample(null);
          }}
        >
          <div
            className="w-full max-w-[640px] max-h-[85vh] rounded-2xl border shadow-2xl flex flex-col overflow-hidden"
            style={{ backgroundColor: "var(--bg-elevated)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-start justify-between gap-3 shrink-0"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div className="min-w-0">
                <h3 className="text-[16.5px] font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                  {viewingExample.company || "Эталонное письмо"}
                </h3>
                <p className="text-[13px] truncate mt-0.5" style={{ color: "var(--text-secondary)" }}>
                  {viewingExample.vacancy_title || "Образец вашего стиля"}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setViewingExample(null)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] shrink-0"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 overflow-y-auto visible-scroll flex-1 min-h-0">
              <div
                className="rounded-xl border p-4 text-[14px] leading-[1.65] whitespace-pre-wrap"
                style={{
                  backgroundColor: "var(--bg-letter)",
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-primary)",
                }}
              >
                {viewingExample.golden_letter}
              </div>
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5 shrink-0"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={async () => {
                  const ok = await copyToClipboard(viewingExample.golden_letter || "");
                  onNotify(ok ? "Образец письма скопирован" : "Ошибка копирования", ok ? "success" : "error");
                }}
                className="btn-outline h-9 px-4 rounded-xl text-[13.5px] font-medium inline-flex items-center gap-1.5"
              >
                <Copy size={14} strokeWidth={1.9} />
                <span>Скопировать</span>
              </button>
              <button
                type="button"
                onClick={() => setViewingExample(null)}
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
