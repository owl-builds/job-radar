import React, { useEffect, useState } from "react";
import {
  Check,
  ExternalLink,
  Eye,
  EyeOff,
  HelpCircle,
  Loader2,
  Pencil,
  Plus,
  Send,
  Trash2,
  Wifi,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  DeadProviderInfo,
  GuiFormState,
  LlmCatalogItem,
  LlmProviderCard,
} from "../../api/types";
import { OtklikLogoMark } from "../layout/Sidebar";

interface KeysTelegramTabProps {
  form: GuiFormState;
  llmCatalog: Record<string, LlmCatalogItem>;
  deadProviders: Record<string, DeadProviderInfo>;
  saving: boolean;
  onChangeForm: (next: GuiFormState) => void;
  onSaveForm: (next?: GuiFormState) => Promise<void>;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const BACKUP_OPTIONS: { kind: string; label: string }[] = [
  { kind: "groq", label: "Groq" },
  { kind: "mistral", label: "Mistral AI" },
  { kind: "openrouter", label: "OpenRouter" },
  { kind: "deepseek", label: "DeepSeek" },
  { kind: "openai", label: "OpenAI" },
  { kind: "ollama", label: "Ollama (локально)" },
];

function splitKeys(raw: string): string[] {
  return String(raw || "")
    .split(/[,\n;\s]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function maskKey(k: string): string {
  if (k.length <= 10) return "••••••";
  return `${k.slice(0, 4)}...${k.slice(-3)}`;
}

export const KeysTelegramTab: React.FC<KeysTelegramTabProps> = ({
  form,
  llmCatalog,
  deadProviders,
  onChangeForm,
  onNotify,
}) => {
  const [guideModalOpen, setGuideModalOpen] = useState(false);
  const [geminiModalOpen, setGeminiModalOpen] = useState(false);
  const [editingBackupIdx, setEditingBackupIdx] = useState<number | null>(null);
  const [showTgToken, setShowTgToken] = useState(false);
  const [addKind, setAddKind] = useState("openrouter");

  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [detectingChat, setDetectingChat] = useState(false);
  const [sendingTestTg, setSendingTestTg] = useState(false);

  useEffect(() => {
    if (!guideModalOpen && !geminiModalOpen && editingBackupIdx === null) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setGuideModalOpen(false);
        setGeminiModalOpen(false);
        setEditingBackupIdx(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [guideModalOpen, geminiModalOpen, editingBackupIdx]);

  const providers: LlmProviderCard[] = form.llm_providers?.length
    ? form.llm_providers
    : [
        {
          id: "primary",
          provider: "gemini",
          model: form.model || "gemini-3.5-flash-lite",
          api_key_env: "GEMINI_API_KEY",
          api_key: form.api_key || "",
          base_url: "",
          enabled: true,
        },
      ];

  const primaryCard = providers[0];
  const backupCards = providers.slice(1);
  const geminiKeys = splitKeys(primaryCard.api_key || form.api_key || "");

  const updateProvider = (idx: number, patch: Partial<LlmProviderCard>) => {
    const nextList = providers.map((card, i) => (i === idx ? { ...card, ...patch } : card));
    const first = nextList[0];
    onChangeForm({
      ...form,
      llm_providers: nextList,
      api_key: first?.api_key ?? form.api_key,
      model: first?.model ?? form.model,
      base_url: first?.base_url ?? form.base_url,
    });
  };

  const handleAddBackup = () => {
    const meta = llmCatalog[addKind];
    const nextId = `backup_${providers.length}`;
    const newCard: LlmProviderCard = {
      id: nextId,
      provider: addKind,
      model: meta?.default_model || "",
      api_key_env: meta?.default_api_key_env || "LLM_API_KEY",
      api_key: "",
      base_url: meta?.default_base_url || "",
      enabled: true,
    };
    const nextList = [...providers, newCard];
    onChangeForm({ ...form, llm_providers: nextList });
    setEditingBackupIdx(nextList.length - 1);
  };

  const handleRemoveProvider = (idx: number) => {
    if (idx <= 0 || providers.length <= 1) return;
    const nextList = providers.filter((_, i) => i !== idx);
    onChangeForm({ ...form, llm_providers: nextList });
    if (editingBackupIdx === idx) setEditingBackupIdx(null);
  };

  const handleTestProvider = async (card: LlmProviderCard, idx: number) => {
    setTestingId(card.id);
    try {
      const res = await api.testLlm({
        provider: card.provider,
        model: card.model,
        api_key: card.api_key,
        api_key_env: card.api_key_env,
        base_url: card.base_url,
      });
      if (res.ok) {
        if (res.auto_switched_model) {
          updateProvider(idx, { model: res.auto_switched_model });
        }
        const modelLabel = res.auto_switched_model || res.model || card.model;
        setTestResults((prev) => ({
          ...prev,
          [card.id]: {
            ok: true,
            text:
              idx === 0 && geminiKeys.length > 1
                ? `Все ${geminiKeys.length} ключей работают · ${modelLabel}`
                : `Ключ работает · ${modelLabel} (${res.latency_ms ?? 0} мс)`,
          },
        }));
        onNotify("Ключ прошёл проверку", "success");
      } else {
        setTestResults((prev) => ({
          ...prev,
          [card.id]: { ok: false, text: res.error || "Ошибка подключения" },
        }));
        onNotify(res.error || "Ключ не прошёл проверку", "error");
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Ошибка проверки";
      setTestResults((prev) => ({ ...prev, [card.id]: { ok: false, text: msg } }));
      onNotify(msg, "error");
    } finally {
      setTestingId(null);
    }
  };

  const handleDetectChat = async () => {
    const token = form.telegram_bot_token.trim();
    if (!token) {
      onNotify("Сначала укажите токен бота (@BotFather)", "error");
      return;
    }
    setDetectingChat(true);
    try {
      const res = await api.detectTelegramChat(token);
      if (res.chat_id) {
        onChangeForm({ ...form, telegram_chat_id: res.chat_id });
        onNotify(res.message || `Chat ID найден: ${res.chat_id}`, "success");
      } else {
        onNotify(res.message || "Напишите боту /start и нажмите снова", "info");
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка поиска Chat ID", "error");
    } finally {
      setDetectingChat(false);
    }
  };

  const handleSendTestTelegram = async () => {
    setSendingTestTg(true);
    try {
      const res = await api.sendTelegramTest({
        token: form.telegram_bot_token.trim(),
        chat_id: form.telegram_chat_id.trim(),
      });
      onNotify(res.message || "Тестовое уведомление отправлено", res.ok ? "success" : "error");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка отправки в Telegram", "error");
    } finally {
      setSendingTestTg(false);
    }
  };

  const primaryTest = testResults[primaryCard.id];
  const primaryDead = deadProviders[primaryCard.id] || deadProviders[primaryCard.provider];
  const tgConnected = Boolean(form.telegram_bot_token?.trim() && form.telegram_chat_id?.trim());
  const activeBackupCard = editingBackupIdx !== null ? providers[editingBackupIdx] : null;

  return (
    <div data-testid="settings-tab-keys">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
        {/* Левая колонка: Основной ИИ + Резервные нейросети */}
        <div className="space-y-4">
          {/* Карточка: Основной ИИ - Google Gemini */}
          <section
            className="rounded-2xl border p-5 space-y-3.5"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            <div className="flex items-start justify-between gap-2">
              <div>
                <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Основной ИИ - Google Gemini
                </h2>
                <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                  Бесплатный ключ · модель {primaryCard.model}
                </p>
              </div>
              <button
                type="button"
                data-testid="btn-gemini-guide"
                onClick={() => setGuideModalOpen(true)}
                className="text-[12.5px] font-medium inline-flex items-center gap-1 hover:underline shrink-0 pt-0.5"
                style={{ color: "var(--accent-soft-text)" }}
              >
                <HelpCircle size={13.5} strokeWidth={2} />
                <span>Где взять ключ?</span>
              </button>
            </div>

            <div
              className="rounded-xl border px-3.5 py-2.5 flex items-center justify-between gap-3"
              style={{
                backgroundColor: "var(--bg-canvas)",
                borderColor: "var(--border-hairline)",
              }}
            >
              <div className="min-w-0">
                {geminiKeys.length > 0 ? (
                  <>
                    <div className="text-[13.5px] font-medium truncate" style={{ color: "var(--text-primary)" }}>
                      Подключено {geminiKeys.length}{" "}
                      {geminiKeys.length === 1 ? "ключ" : geminiKeys.length < 5 ? "ключа" : "ключей"} с авторотацией
                    </div>
                    <div className="text-[12px] font-mono-code truncate mt-0.5" style={{ color: "var(--text-muted)" }}>
                      {geminiKeys.slice(0, 2).map(maskKey).join(", ")}
                      {geminiKeys.length > 2 ? ` и ещё ${geminiKeys.length - 2}` : ""}
                    </div>
                  </>
                ) : (
                  <div className="text-[13px]" style={{ color: "var(--text-muted)" }}>
                    Ключи пока не добавлены
                  </div>
                )}
              </div>

              <button
                type="button"
                onClick={() => setGeminiModalOpen(true)}
                className="btn-outline h-8 px-3 rounded-lg text-[12.5px] font-medium shrink-0"
              >
                Изменить
              </button>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2.5">
              <div className="min-w-0">
                {primaryTest ? (
                  <span
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12.5px] font-medium"
                    style={{
                      backgroundColor: primaryTest.ok ? "var(--status-high-bg)" : "var(--status-danger-bg)",
                      color: primaryTest.ok ? "var(--status-high)" : "var(--status-danger)",
                    }}
                  >
                    {primaryTest.ok && <Check size={13} strokeWidth={2.4} />}
                    <span className="truncate">{primaryTest.text}</span>
                  </span>
                ) : primaryDead ? (
                  <span
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12.5px] font-medium"
                    style={{ backgroundColor: "var(--status-danger-bg)", color: "var(--status-danger)" }}
                  >
                    <span>Временно недоступен: {primaryDead.reason}</span>
                  </span>
                ) : geminiKeys.length > 0 ? (
                  <span
                    className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[12.5px] font-medium"
                    style={{ backgroundColor: "var(--status-high-bg)", color: "var(--status-high)" }}
                  >
                    <Check size={13} strokeWidth={2.4} />
                    <span>Готов к работе</span>
                  </span>
                ) : null}
              </div>

              <button
                type="button"
                data-testid="btn-test-gemini"
                onClick={() => void handleTestProvider(primaryCard, 0)}
                disabled={testingId === primaryCard.id || geminiKeys.length === 0}
                className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
              >
                {testingId === primaryCard.id ? (
                  <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                ) : (
                  <Wifi size={14} strokeWidth={1.9} />
                )}
                <span>Проверить ключи</span>
              </button>
            </div>
          </section>

          {/* Карточка: Резервные нейросети */}
          <section
            className="rounded-2xl border p-5 space-y-3"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            <div>
              <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Резервные нейросети
              </h2>
              <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                Автоматический запасной вариант при лимитах основного сервиса
              </p>
            </div>

            <div
              className="divide-y max-h-[210px] overflow-y-auto visible-scroll"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              {backupCards.length === 0 ? (
                <div className="py-2.5 text-[13px]" style={{ color: "var(--text-muted)" }}>
                  Резервные провайдеры не добавлены. Рекомендуем подключить Groq, Mistral или OpenRouter.
                </div>
              ) : (
                backupCards.map((card, relIdx) => {
                  const idx = relIdx + 1;
                  const meta = llmCatalog[card.provider];
                  const hasKey = Boolean(card.api_key?.trim() || card.provider === "ollama");

                  return (
                    <div key={`${card.id}-${idx}`} className="py-2.5 flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <div className="text-[13.5px] font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                          {meta?.label || card.provider}
                        </div>
                        {card.model && (
                          <div className="text-[11.5px] truncate" style={{ color: "var(--text-muted)" }}>
                            {card.model}
                          </div>
                        )}
                      </div>

                      <div className="flex items-center gap-1.5 shrink-0">
                        <span
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11.5px] font-medium whitespace-nowrap"
                          style={
                            hasKey && card.enabled
                              ? { backgroundColor: "var(--status-high-bg)", color: "var(--status-high)" }
                              : { backgroundColor: "var(--bg-subtle)", color: "var(--text-muted)" }
                          }
                        >
                          {hasKey && card.enabled && <Check size={11.5} strokeWidth={2.4} />}
                          <span>{hasKey && card.enabled ? `Резерв ${idx}` : "Выкл"}</span>
                        </span>

                        <button
                          type="button"
                          onClick={() => setEditingBackupIdx(idx)}
                          className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                          style={{ color: "var(--text-muted)" }}
                          title="Редактировать ключ и модель"
                        >
                          <Pencil size={13.5} strokeWidth={1.85} />
                        </button>

                        <button
                          type="button"
                          onClick={() => handleRemoveProvider(idx)}
                          className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                          style={{ color: "var(--text-muted)" }}
                          title="Удалить резервный провайдер"
                        >
                          <Trash2 size={13.5} strokeWidth={1.85} />
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>

            <div className="flex items-center gap-2 pt-1">
              <select
                value={addKind}
                onChange={(e) => setAddKind(e.target.value)}
                className="flex-1 h-9 px-3 rounded-xl border text-[13px]"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              >
                {BACKUP_OPTIONS.map((opt) => (
                  <option key={opt.kind} value={opt.kind}>
                    {opt.label}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={handleAddBackup}
                className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0"
              >
                <Plus size={14} strokeWidth={2} />
                <span>Добавить резерв</span>
              </button>
            </div>
          </section>
        </div>

        {/* Правая колонка: Уведомления в Telegram */}
        <section
          className="rounded-2xl border p-5 space-y-3"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-card)",
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[15.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
              Уведомления в Telegram
            </h2>
            {tgConnected ? (
              <span
                className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-lg text-[12px] font-medium"
                style={{ backgroundColor: "var(--status-high-bg)", color: "var(--status-high)" }}
              >
                <Check size={12.5} strokeWidth={2.4} />
                <span>Бот подключён</span>
              </span>
            ) : (
              <span className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                Не настроен
              </span>
            )}
          </div>

          <div className="space-y-2.5">
            <div className="space-y-1">
              <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Токен бота (@BotFather)
              </label>
              <div
                className="h-9 px-3 rounded-xl border flex items-center gap-2"
                style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
              >
                <input
                  type={showTgToken ? "text" : "password"}
                  value={form.telegram_bot_token}
                  onChange={(e) => onChangeForm({ ...form, telegram_bot_token: e.target.value })}
                  placeholder="123456789:AAH..."
                  className="flex-1 min-w-0 bg-transparent text-[13px] font-mono-code outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowTgToken((v) => !v)}
                  style={{ color: "var(--text-muted)" }}
                  aria-label={showTgToken ? "Скрыть токен" : "Показать токен"}
                >
                  {showTgToken ? <EyeOff size={14.5} /> : <Eye size={14.5} />}
                </button>
              </div>
            </div>

            <div className="grid grid-cols-[1fr_auto_auto] gap-2 items-end">
              <div className="space-y-1 min-w-0">
                <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  Ваш Chat ID
                </label>
                <input
                  value={form.telegram_chat_id}
                  onChange={(e) => onChangeForm({ ...form, telegram_chat_id: e.target.value })}
                  placeholder="123456789"
                  className="w-full h-9 px-3 rounded-xl border text-[13px] font-mono-code tabular-nums outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <button
                type="button"
                onClick={() => void handleDetectChat()}
                disabled={detectingChat}
                className="btn-outline h-9 px-3 rounded-xl text-[12.5px] font-medium shrink-0"
              >
                {detectingChat ? "Ищу..." : "Найти чат"}
              </button>

              <div className="space-y-1">
                <label className="text-[12px] font-medium block text-center" style={{ color: "var(--text-muted)" }}>
                  UTC
                </label>
                <input
                  type="number"
                  min={-12}
                  max={14}
                  value={form.tz_offset_hours}
                  onChange={(e) => onChangeForm({ ...form, tz_offset_hours: Number(e.target.value) || 0 })}
                  className="w-14 h-9 px-1.5 rounded-xl border text-[13px] text-center tabular-nums outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  title="Часовой пояс (смещение UTC в часах)"
                />
              </div>
            </div>

            <button
              type="button"
              data-testid="btn-send-telegram-test"
              onClick={() => void handleSendTestTelegram()}
              disabled={sendingTestTg}
              className="btn-outline h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-2"
              style={{
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
            >
              {sendingTestTg ? (
                <Loader2 size={14} strokeWidth={2} className="animate-spin" />
              ) : (
                <Send size={13.5} strokeWidth={1.9} />
              )}
              <span>Прислать тестовое уведомление</span>
            </button>
          </div>

          {/* Компактное превью уведомления в телефоне */}
          <div
            className="rounded-xl border p-3.5 space-y-2.5"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="text-[12px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Как выглядят уведомления в телефоне
            </div>

            <div className="flex items-start gap-2.5">
              <OtklikLogoMark size={28} />
              <div className="flex-1 min-w-0 space-y-1.5">
                <div
                  className="rounded-xl border p-3 text-[12px] leading-snug space-y-1"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--text-primary)",
                  }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-bold">Отклик</span>
                    <span className="text-[11px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                      14:20
                    </span>
                  </div>
                  <div className="tabular-nums">1. Менеджер проектов - Альфа (88%) · 140-200 тыс. ₽</div>
                  <div className="tabular-nums">2. Аналитик данных - Вектор (85%) · 160-220 тыс. ₽</div>
                  <div style={{ color: "var(--text-secondary)" }}>Черновики писем готовы во Входящих.</div>
                </div>

                <div className="grid grid-cols-2 gap-1.5">
                  <div
                    className="h-7 rounded-lg border flex items-center justify-center text-[11.5px] font-medium"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--text-primary)",
                    }}
                  >
                    Просмотрено / Скрыть
                  </div>
                  <div
                    className="h-7 rounded-lg border flex items-center justify-center text-[11.5px] font-medium"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--text-primary)",
                    }}
                  >
                    Удалить
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>
      </div>

      {/* Модалка инструкции «Где взять ключ за 1 минуту?» */}
      {guideModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 bg-slate-950/45 backdrop-blur-[2px] animate-fade-up"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setGuideModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[540px] rounded-2xl border shadow-2xl overflow-hidden"
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Где взять бесплатный ключ Google Gemini?
              </h3>
              <button
                type="button"
                onClick={() => setGuideModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4 text-[14px]" style={{ color: "var(--text-primary)" }}>
              <ol className="list-decimal list-inside space-y-2 leading-relaxed">
                <li>Откройте Google AI Studio и войдите в обычный Google-аккаунт.</li>
                <li>Нажмите Create API key и скопируйте созданный ключ.</li>
                <li>Вставьте ключ в настройках Gemini. Для защиты от лимитов можно добавить несколько ключей через запятую.</li>
              </ol>

              <a
                href="https://aistudio.google.com/apikey"
                target="_blank"
                rel="noopener noreferrer"
                className="btn-primary h-9.5 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
              >
                <span>Открыть Google AI Studio</span>
                <ExternalLink size={14} strokeWidth={2} />
              </a>
            </div>
          </div>
        </div>
      )}

      {/* Модалка редактирования ключей Gemini */}
      {geminiModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 bg-slate-950/45 backdrop-blur-[2px] animate-fade-up"
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setGeminiModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[600px] rounded-2xl border shadow-2xl overflow-hidden flex flex-col"
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                API-ключи Google Gemini
              </h3>
              <button
                type="button"
                onClick={() => setGeminiModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4">
              <div className="space-y-1.5">
                <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  Ключи (один или несколько через запятую для авторотации)
                </label>
                <textarea
                  autoFocus
                  rows={4}
                  value={primaryCard.api_key}
                  onChange={(e) => updateProvider(0, { api_key: e.target.value })}
                  placeholder="Ключ Google AI Studio (или несколько через запятую)"
                  className="w-full rounded-xl border p-3.5 text-[13px] font-mono-code outline-none resize-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <div className="space-y-1.5">
                <label className="text-[13px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  Модель
                </label>
                <input
                  list="gemini-models-list"
                  value={primaryCard.model}
                  onChange={(e) => updateProvider(0, { model: e.target.value })}
                  className="w-full h-9.5 px-3 rounded-xl border text-[13px] font-mono-code outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
                <datalist id="gemini-models-list">
                  {(llmCatalog.gemini?.models || ["gemini-3.5-flash-lite"]).map((m) => (
                    <option key={m} value={m} />
                  ))}
                </datalist>
              </div>
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setGeminiModalOpen(false)}
                className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold"
              >
                Готово
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Модалка редактирования резервного провайдера */}
      {editingBackupIdx !== null && activeBackupCard && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setEditingBackupIdx(null);
          }}
        >
          <div
            className="w-full max-w-[560px] rounded-2xl border shadow-2xl overflow-hidden flex flex-col"
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Резервная нейросеть: {llmCatalog[activeBackupCard.provider]?.label || activeBackupCard.provider}
              </h3>
              <button
                type="button"
                onClick={() => setEditingBackupIdx(null)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-3.5">
              {activeBackupCard.provider !== "ollama" &&
                llmCatalog[activeBackupCard.provider]?.requires_key !== false && (
                <div className="space-y-1">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    API-ключ
                  </label>
                  <input
                    type="password"
                    value={activeBackupCard.api_key}
                    onChange={(e) => updateProvider(editingBackupIdx, { api_key: e.target.value })}
                    placeholder="Вставьте ключ"
                    className="w-full h-9.5 px-3 rounded-xl border text-[13px] font-mono-code outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    Модель
                  </label>
                  <input
                    value={activeBackupCard.model}
                    onChange={(e) => updateProvider(editingBackupIdx, { model: e.target.value })}
                    className="w-full h-9.5 px-3 rounded-xl border text-[13px] font-mono-code outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    Base URL
                  </label>
                  <input
                    value={activeBackupCard.base_url}
                    onChange={(e) => updateProvider(editingBackupIdx, { base_url: e.target.value })}
                    className="w-full h-9.5 px-3 rounded-xl border text-[13px] font-mono-code outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                </div>
              </div>

              <div className="flex items-center justify-between pt-1">
                <label className="inline-flex items-center gap-2 text-[13.5px] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={activeBackupCard.enabled}
                    onChange={(e) => updateProvider(editingBackupIdx, { enabled: e.target.checked })}
                    className="w-4 h-4 accent-[var(--accent-primary)] rounded"
                  />
                  <span>Провайдер активен</span>
                </label>

                <button
                  type="button"
                  onClick={() => void handleTestProvider(activeBackupCard, editingBackupIdx)}
                  disabled={testingId === activeBackupCard.id}
                  className="btn-outline h-8.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                >
                  {testingId === activeBackupCard.id && <Loader2 size={13} className="animate-spin" />}
                  <span>Проверить</span>
                </button>
              </div>

              {testResults[activeBackupCard.id] && (
                <div
                  className="text-[13px] font-medium"
                  style={{
                    color: testResults[activeBackupCard.id].ok ? "var(--status-high)" : "var(--status-danger)",
                  }}
                >
                  {testResults[activeBackupCard.id].text}
                </div>
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={() => setEditingBackupIdx(null)}
                className="btn-primary h-9 px-5 rounded-xl text-[13.5px] font-semibold"
              >
                Готово
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
