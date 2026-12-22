import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Bell,
  BookOpen,
  Check,
  Copy,
  Download,
  ExternalLink,
  Eye,
  EyeOff,
  FileKey2,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Send,
  ShieldCheck,
  Trash2,
  Upload,
  Wifi,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  DeadProviderInfo,
  GuiFormState,
  KeysBundleSummary,
  LlmCatalogItem,
  LlmProviderCard,
} from "../../api/types";
import { detectBrowserTzOffsetHours } from "../../utils/v4";
import { OtklikLogoMark } from "../layout/Sidebar";

interface KeysTelegramTabProps {
  form: GuiFormState;
  llmCatalog: Record<string, LlmCatalogItem>;
  deadProviders: Record<string, DeadProviderInfo>;
  saving: boolean;
  onChangeForm: (next: GuiFormState) => void;
  onSaveForm: (next?: GuiFormState) => Promise<void>;
  onReloadAll?: () => Promise<void>;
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

function generateReadablePassphrase(): string {
  const digits = "0123456789";
  const chars = "abcdefghjkmnpqrstuvwxyz23456789";
  const buf = new Uint32Array(8);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(buf);
  } else {
    for (let i = 0; i < buf.length; i++) {
      buf[i] = Math.floor(Math.random() * 0xffffffff);
    }
  }
  let numPart = "";
  for (let i = 0; i < 4; i++) {
    numPart += digits[buf[i] % digits.length];
  }
  let tailPart = "";
  for (let i = 4; i < 8; i++) {
    tailPart += chars[buf[i] % chars.length];
  }
  return `otklik-${numPart}-${tailPart}`;
}

function formatKeyCountRu(count: number): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return `${count} ключ`;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${count} ключа`;
  return `${count} ключей`;
}

function formatBundleDate(iso: string): string {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export const KeysTelegramTab: React.FC<KeysTelegramTabProps> = ({
  form,
  llmCatalog,
  deadProviders,
  onChangeForm,
  onSaveForm,
  onReloadAll,
  onNotify,
}) => {
  const [guideModalOpen, setGuideModalOpen] = useState(false);
  const [tgGuideModalOpen, setTgGuideModalOpen] = useState(false);
  const [geminiModalOpen, setGeminiModalOpen] = useState(false);
  const [editingBackupIdx, setEditingBackupIdx] = useState<number | null>(null);
  const [showTgToken, setShowTgToken] = useState(false);
  const [addKind, setAddKind] = useState("openrouter");

  const [testingId, setTestingId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; text: string }>>({});
  const [detectingChat, setDetectingChat] = useState(false);
  const [sendingTestTg, setSendingTestTg] = useState(false);

  // Состояние модалки «Экспорт ключей»
  const [exportModalOpen, setExportModalOpen] = useState(false);
  const [exportIncludeLlm, setExportIncludeLlm] = useState(true);
  const [exportIncludeTg, setExportIncludeTg] = useState(false);
  const [exportIncludeSettings, setExportIncludeSettings] = useState(false);
  const [exportPassphrase, setExportPassphrase] = useState("");
  const [showExportPass, setShowExportPass] = useState(false);
  const [copiedExportPass, setCopiedExportPass] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [exportDoneFilename, setExportDoneFilename] = useState("");

  // Состояние модалки «Импорт ключей»
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [importFileName, setImportFileName] = useState("");
  const [importContent, setImportContent] = useState("");
  const [importPassphrase, setImportPassphrase] = useState("");
  const [showImportPass, setShowImportPass] = useState(false);
  const [importDragging, setImportDragging] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState("");
  const [importPreview, setImportPreview] = useState<KeysBundleSummary | null>(null);
  const [applyLlm, setApplyLlm] = useState(true);
  const [applyTg, setApplyTg] = useState(false);
  const [applySettings, setApplySettings] = useState(false);

  const importFileInputRef = useRef<HTMLInputElement>(null);

  const openExportModal = () => {
    setExportIncludeLlm(true);
    setExportIncludeTg(false);
    setExportIncludeSettings(false);
    setExportPassphrase("");
    setShowExportPass(false);
    setCopiedExportPass(false);
    setExportError("");
    setExportDoneFilename("");
    setExportModalOpen(true);
  };

  const closeExportModal = () => {
    setExportModalOpen(false);
    setExportPassphrase("");
    setExportError("");
    setExportDoneFilename("");
  };

  const openImportModal = () => {
    setImportFileName("");
    setImportContent("");
    setImportPassphrase("");
    setShowImportPass(false);
    setImportDragging(false);
    setImportError("");
    setImportPreview(null);
    setApplyLlm(true);
    setApplyTg(false);
    setApplySettings(false);
    setImportModalOpen(true);
  };

  const closeImportModal = () => {
    setImportModalOpen(false);
    setImportContent("");
    setImportPassphrase("");
    setImportError("");
    setImportPreview(null);
  };

  // Тихо определяем смещение часового пояса из браузера, убирая ручное поле UTC с глаз пользователя
  useEffect(() => {
    const detected = detectBrowserTzOffsetHours();
    if (form.tz_offset_hours !== detected) {
      onChangeForm({ ...form, tz_offset_hours: detected });
    }
  }, [form.profile_id]);

  useEffect(() => {
    if (
      !guideModalOpen &&
      !tgGuideModalOpen &&
      !geminiModalOpen &&
      editingBackupIdx === null &&
      !exportModalOpen &&
      !importModalOpen
    ) {
      return;
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setGuideModalOpen(false);
        setTgGuideModalOpen(false);
        setGeminiModalOpen(false);
        setEditingBackupIdx(null);
        if (exportModalOpen) closeExportModal();
        if (importModalOpen) closeImportModal();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [guideModalOpen, tgGuideModalOpen, geminiModalOpen, editingBackupIdx, exportModalOpen, importModalOpen]);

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

  const handleGeneratePassphrase = () => {
    const generated = generateReadablePassphrase();
    setExportPassphrase(generated);
    setShowExportPass(true);
    setExportError("");
    setCopiedExportPass(false);
  };

  const handleCopyExportPassphrase = async () => {
    const val = exportPassphrase.trim();
    if (!val) return;
    try {
      await navigator.clipboard.writeText(val);
      setCopiedExportPass(true);
      onNotify("Пароль скопирован в буфер обмена", "success");
      window.setTimeout(() => setCopiedExportPass(false), 1800);
    } catch {
      onNotify("Не удалось скопировать пароль автоматически", "error");
    }
  };

  const handleExportBundle = async () => {
    const pw = exportPassphrase.trim();
    if (pw.length < 4) {
      setExportError("Укажите пароль длиной минимум 4 символа");
      return;
    }
    if (!exportIncludeLlm && !exportIncludeTg && !exportIncludeSettings) {
      setExportError("Выберите хотя бы один раздел для экспорта");
      return;
    }
    setExporting(true);
    setExportError("");
    setExportDoneFilename("");
    try {
      await onSaveForm(form);
      const res = await api.exportKeysBundle({
        passphrase: pw,
        include_llm_keys: exportIncludeLlm,
        include_telegram: exportIncludeTg,
        include_app_settings: exportIncludeSettings,
      });
      const blob = new Blob([res.content], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = res.filename || "otklik-keys.otklik-keys";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setExportDoneFilename(res.filename);
      onNotify(`Файл ${res.filename} скачан`, "success");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось экспортировать ключи";
      setExportError(msg);
    } finally {
      setExporting(false);
    }
  };

  const handleSelectImportFile = async (file: File | null) => {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      setImportError("Файл слишком большой (максимум 2 МБ)");
      return;
    }
    try {
      const text = await file.text();
      setImportFileName(file.name);
      setImportContent(text);
      setImportError("");
      setImportPreview(null);
    } catch {
      setImportError("Не удалось прочитать выбранный файл");
    }
  };

  const handlePreviewBundle = async () => {
    if (!importContent.trim()) {
      setImportError("Сначала выберите файл .otklik-keys");
      return;
    }
    if (!importPassphrase.trim()) {
      setImportError("Введите пароль от файла");
      return;
    }
    setPreviewing(true);
    setImportError("");
    setImportPreview(null);
    try {
      const res = await api.previewKeysBundle({
        content: importContent,
        passphrase: importPassphrase,
      });
      setImportPreview(res.summary);
      setApplyLlm((res.summary.llm_providers?.length || 0) > 0);
      setApplyTg(false);
      setApplySettings(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Неверный пароль или файл повреждён";
      setImportError(msg);
    } finally {
      setPreviewing(false);
    }
  };

  const handleImportBundle = async () => {
    if (!importPreview || !importContent.trim()) return;
    const willApplyLlm = applyLlm && (importPreview.llm_providers?.length || 0) > 0;
    const willApplyTg = applyTg && importPreview.has_telegram;
    const willApplySettings = applySettings && importPreview.has_app_settings;
    if (!willApplyLlm && !willApplyTg && !willApplySettings) {
      setImportError("Отметьте хотя бы один пункт для загрузки");
      return;
    }
    setImporting(true);
    setImportError("");
    try {
      const res = await api.importKeysBundle({
        content: importContent,
        passphrase: importPassphrase,
        apply_llm_keys: willApplyLlm,
        apply_telegram: willApplyTg,
        apply_app_settings: willApplySettings,
      });
      if (onReloadAll) {
        await onReloadAll();
      }
      const parts: string[] = [];
      if (res.applied.llm_keys_count > 0) {
        parts.push(`ключей ИИ: ${res.applied.llm_keys_count}`);
      }
      if (res.applied.telegram_updated) {
        parts.push("Telegram обновлён");
      }
      if (res.applied.settings_updated) {
        parts.push("общие настройки применены");
      }
      closeImportModal();
      onNotify(
        parts.length > 0 ? `Ключи загружены (${parts.join(", ")})` : "Ключи успешно загружены",
        "success",
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Не удалось загрузить ключи";
      setImportError(msg);
    } finally {
      setImporting(false);
    }
  };

  const primaryTest = testResults[primaryCard.id];
  const primaryDead = deadProviders[primaryCard.id] || deadProviders[primaryCard.provider];
  const tgConnected = Boolean(form.telegram_bot_token?.trim() && form.telegram_chat_id?.trim());
  const activeBackupCard = editingBackupIdx !== null ? providers[editingBackupIdx] : null;
  const notifyDesktop = form.notify_desktop ?? true;
  const notifyTelegram = form.notify_telegram ?? tgConnected;
  const notifySound = form.notify_sound ?? false;

  return (
    <div data-testid="settings-tab-keys" className="space-y-3">
      {/* Компактная панель экспорта и импорта зашифрованных ключей */}
      <div
        className="rounded-2xl border px-4 py-2 flex flex-wrap items-center justify-between gap-3"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="w-7.5 h-7.5 rounded-xl flex items-center justify-center shrink-0"
            style={{ backgroundColor: "var(--accent-soft)", color: "var(--accent-soft-text)" }}
          >
            <FileKey2 size={15} strokeWidth={1.9} />
          </div>
          <div className="min-w-0">
            <div className="text-[13.5px] font-semibold leading-tight" style={{ color: "var(--text-primary)" }}>
              Перенос API-ключей через .otklik-keys
            </div>
            <div className="text-[12px] truncate" style={{ color: "var(--text-muted)" }}>
              Зашифрованный файл с паролем: резюме, профиль и база вакансий не экспортируются
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            data-testid="btn-export-keys"
            onClick={openExportModal}
            className="btn-outline h-8 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5"
          >
            <Download size={13.5} strokeWidth={1.9} />
            <span>Экспорт ключей</span>
          </button>
          <button
            type="button"
            data-testid="btn-import-keys"
            onClick={openImportModal}
            className="btn-outline h-8 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5"
          >
            <Upload size={13.5} strokeWidth={1.9} />
            <span>Импорт ключей</span>
          </button>
        </div>
      </div>

      {/* Компактная полоса: Куда присылать уведомления */}
      <div
        data-testid="notifications-channel-bar"
        className="rounded-2xl border px-4 py-2.5 flex flex-wrap items-center justify-between gap-3"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div className="flex items-center gap-2 shrink-0">
          <Bell size={15} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
          <span className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
            Куда присылать уведомления
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-5">
          {(
            [
              {
                id: "desktop",
                label: "На компьютере (Windows)",
                checked: notifyDesktop,
                onToggle: (v: boolean) => onChangeForm({ ...form, notify_desktop: v }),
              },
              {
                id: "telegram",
                label: "В Telegram",
                checked: notifyTelegram,
                onToggle: (v: boolean) => onChangeForm({ ...form, notify_telegram: v }),
              },
              {
                id: "sound",
                label: "Тихий звук",
                checked: notifySound,
                onToggle: (v: boolean) => onChangeForm({ ...form, notify_sound: v }),
              },
            ] as const
          ).map((item) => (
            <label
              key={item.id}
              className="inline-flex items-center gap-2 text-[13px] cursor-pointer select-none"
            >
              <button
                type="button"
                role="switch"
                data-notify-toggle={item.id}
                aria-checked={item.checked}
                onClick={() => item.onToggle(!item.checked)}
                className="w-8.5 h-5 rounded-full p-0.5 transition-colors flex items-center shrink-0"
                style={{
                  backgroundColor: item.checked ? "var(--accent-primary)" : "var(--border-strong)",
                  justifyContent: item.checked ? "flex-end" : "flex-start",
                }}
              >
                <span className="w-4 h-4 rounded-full bg-white shadow-sm block" />
              </button>
              <span style={{ color: item.checked ? "var(--text-primary)" : "var(--text-secondary)" }}>
                {item.label}
              </span>
            </label>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3.5 items-start">
        {/* Левая колонка: Основной ИИ + Резервные нейросети */}
        <div className="space-y-3.5">
          {/* Карточка: Основной ИИ - Google Gemini */}
          <section
            className="rounded-2xl border p-4.5 space-y-3"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <h2 className="text-[15px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Основной ИИ - Google Gemini
                </h2>
                <p className="text-[12px] mt-0.5 truncate" style={{ color: "var(--text-muted)" }}>
                  Бесплатный ключ · модель {primaryCard.model}
                </p>
              </div>
              <button
                type="button"
                data-testid="btn-gemini-guide"
                onClick={() => setGuideModalOpen(true)}
                className="h-7.5 px-2.5 rounded-lg border text-[12px] font-semibold inline-flex items-center gap-1.5 shrink-0 transition-opacity hover:opacity-90"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent-soft-border)",
                  color: "var(--accent-soft-text)",
                }}
              >
                <BookOpen size={12.5} strokeWidth={2} />
                <span>Инструкция (1 мин)</span>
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
            className="rounded-2xl border p-4.5 space-y-2.5"
            style={{
              backgroundColor: "var(--bg-surface)",
              borderColor: "var(--border-hairline)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            <div>
              <h2 className="text-[15px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Резервные нейросети
              </h2>
              <p className="text-[12px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                Автоматический запасной вариант при лимитах основного сервиса
              </p>
            </div>

            <div
              className="divide-y max-h-[156px] overflow-y-auto visible-scroll"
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
          className="rounded-2xl border p-4.5 space-y-2.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-card)",
          }}
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <h2 className="text-[15px] font-semibold truncate" style={{ color: "var(--text-primary)" }}>
                Уведомления в Telegram
              </h2>
              {tgConnected ? (
                <span
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11.5px] font-medium shrink-0"
                  style={{ backgroundColor: "var(--status-high-bg)", color: "var(--status-high)" }}
                >
                  <Check size={11.5} strokeWidth={2.4} />
                  <span>Подключён</span>
                </span>
              ) : (
                <span className="text-[11.5px] shrink-0" style={{ color: "var(--text-muted)" }}>
                  Не настроен
                </span>
              )}
            </div>

            <button
              type="button"
              data-testid="btn-telegram-guide"
              onClick={() => setTgGuideModalOpen(true)}
              className="h-7.5 px-2.5 rounded-lg border text-[12px] font-semibold inline-flex items-center gap-1.5 shrink-0 transition-opacity hover:opacity-90"
              style={{
                backgroundColor: "var(--accent-soft)",
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
            >
              <BookOpen size={12.5} strokeWidth={2} />
              <span>Инструкция (1 мин)</span>
            </button>
          </div>

          <div className="space-y-2">
            <div className="space-y-1">
              <label className="text-[12px] font-medium" style={{ color: "var(--text-secondary)" }}>
                Токен бота (@BotFather)
              </label>
              <div
                className="h-8.5 px-3 rounded-xl border flex items-center gap-2"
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

            <div className="grid grid-cols-[1fr_auto] gap-2 items-end">
              <div className="space-y-1 min-w-0">
                <label className="text-[12px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  Ваш Chat ID
                </label>
                <input
                  value={form.telegram_chat_id}
                  onChange={(e) => onChangeForm({ ...form, telegram_chat_id: e.target.value })}
                  placeholder="123456789"
                  className="w-full h-8.5 px-3 rounded-xl border text-[13px] font-mono-code tabular-nums outline-none"
                  style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                />
              </div>

              <button
                type="button"
                data-testid="btn-detect-telegram-chat"
                onClick={() => void handleDetectChat()}
                disabled={detectingChat}
                className="btn-outline h-8.5 px-3 rounded-xl text-[12.5px] font-medium shrink-0 whitespace-nowrap"
              >
                {detectingChat ? "Определяем..." : "Определить автоматически"}
              </button>
            </div>

            <button
              type="button"
              data-testid="btn-send-telegram-test"
              onClick={() => void handleSendTestTelegram()}
              disabled={sendingTestTg}
              className="btn-outline h-8.5 px-3.5 rounded-xl text-[12.5px] font-semibold inline-flex items-center gap-2"
              style={{
                borderColor: "var(--accent-soft-border)",
                color: "var(--accent-soft-text)",
              }}
            >
              {sendingTestTg ? (
                <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />
              ) : (
                <Send size={13} strokeWidth={1.9} />
              )}
              <span>Прислать тестовое уведомление</span>
            </button>
          </div>

          {/* Компактное превью уведомления в телефоне */}
          <div
            className="rounded-xl border p-3 space-y-2"
            style={{
              backgroundColor: "var(--bg-canvas)",
              borderColor: "var(--border-hairline)",
            }}
          >
            <div className="text-[11.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
              Как выглядят уведомления в телефоне
            </div>

            <div className="flex items-start gap-2.5">
              <OtklikLogoMark size={26} />
              <div className="flex-1 min-w-0 space-y-1.5">
                <div
                  className="rounded-xl border p-2.5 text-[11.5px] leading-snug space-y-0.5"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                    color: "var(--text-primary)",
                  }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-bold">Отклик</span>
                    <span className="text-[10.5px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                      14:20
                    </span>
                  </div>
                  <div className="tabular-nums truncate">1. Менеджер проектов - Альфа (88%) · 140-200 тыс. ₽</div>
                  <div className="tabular-nums truncate">2. Аналитик данных - Вектор (85%) · 160-220 тыс. ₽</div>
                  <div style={{ color: "var(--text-secondary)" }}>Черновики писем готовы во Входящих.</div>
                </div>

                <div className="grid grid-cols-2 gap-1.5">
                  <div
                    className="h-6.5 rounded-lg border flex items-center justify-center text-[11px] font-medium"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      borderColor: "var(--border-hairline)",
                      color: "var(--text-primary)",
                    }}
                  >
                    Просмотрено / Скрыть
                  </div>
                  <div
                    className="h-6.5 rounded-lg border flex items-center justify-center text-[11px] font-medium"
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
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setGuideModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[540px] rounded-2xl border overflow-hidden"
            style={{
              backgroundColor: "var(--bg-elevated)",
              borderColor: "var(--border-strong)",
              boxShadow: "var(--shadow-popover)",
            }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Как получить бесплатный ключ Google Gemini (1 мин)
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
              <ol className="list-decimal list-inside space-y-2.5 leading-relaxed">
                <li>
                  Откройте{" "}
                  <a
                    href="https://aistudio.google.com/apikey"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-semibold hover:underline"
                    style={{ color: "var(--accent-soft-text)" }}
                  >
                    aistudio.google.com
                  </a>{" "}
                  и войдите под обычным Google-аккаунтом.
                </li>
                <li>Нажмите Create API key и скопируйте созданную строку ключа.</li>
                <li>Нажмите «Изменить» в карточке Gemini, вставьте ключ (можно несколько через запятую) и нажмите «Проверить ключи».</li>
              </ol>

              <div className="flex items-center justify-between gap-3 pt-1">
                <a
                  href="https://aistudio.google.com/apikey"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-primary h-9.5 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
                >
                  <span>Открыть Google AI Studio</span>
                  <ExternalLink size={14} strokeWidth={2} />
                </a>
                <button
                  type="button"
                  onClick={() => setGuideModalOpen(false)}
                  className="btn-outline h-9.5 px-4 rounded-xl text-[13px] font-medium"
                >
                  Закрыть
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Модалка инструкции «Как подключить Telegram за 1 минуту» */}
      {tgGuideModalOpen && (
        <div
          data-testid="modal-telegram-guide"
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setTgGuideModalOpen(false);
          }}
        >
          <div
            className="w-full max-w-[540px] rounded-2xl border overflow-hidden"
            style={{
              backgroundColor: "var(--bg-elevated)",
              borderColor: "var(--border-strong)",
              boxShadow: "var(--shadow-popover)",
            }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Подключение Telegram-уведомлений (1 мин)
              </h3>
              <button
                type="button"
                onClick={() => setTgGuideModalOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4 text-[14px]" style={{ color: "var(--text-primary)" }}>
              <ol className="list-decimal list-inside space-y-2.5 leading-relaxed">
                <li>
                  Откройте{" "}
                  <a
                    href="https://t.me/BotFather"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-semibold hover:underline"
                    style={{ color: "var(--accent-soft-text)" }}
                  >
                    t.me/BotFather
                  </a>
                  , отправьте команду <code className="font-mono-code text-[13px] px-1.5 py-0.5 rounded" style={{ backgroundColor: "var(--bg-subtle)" }}>/newbot</code>, задайте имя и скопируйте токен бота.
                </li>
                <li>Откройте своего нового бота по ссылке из сообщения BotFather и нажмите кнопку Start.</li>
                <li>Вставьте токен в Отклике и нажмите «Определить автоматически», чтобы подтянуть ваш Chat ID.</li>
              </ol>

              <div className="flex items-center justify-between gap-3 pt-1">
                <a
                  href="https://t.me/BotFather"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-primary h-9.5 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
                >
                  <span>Открыть @BotFather</span>
                  <ExternalLink size={14} strokeWidth={2} />
                </a>
                <button
                  type="button"
                  onClick={() => setTgGuideModalOpen(false)}
                  className="btn-outline h-9.5 px-4 rounded-xl text-[13px] font-medium"
                >
                  Закрыть
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Модалка редактирования ключей Gemini */}
      {geminiModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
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

      {/* Модалка «Экспорт ключей» */}
      {exportModalOpen && (
        <div
          data-testid="modal-export-keys"
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) closeExportModal();
          }}
        >
          <div
            className="w-full max-w-[540px] rounded-2xl border shadow-2xl overflow-hidden flex flex-col"
            style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-strong)" }}
          >
            <div
              className="px-6 py-4 border-b flex items-center justify-between gap-3"
              style={{ borderColor: "var(--border-hairline)" }}
            >
              <div>
                <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Экспорт ключей
                </h3>
                <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                  Ключи шифруются вашим паролем локально в файл .otklik-keys
                </p>
              </div>
              <button
                type="button"
                onClick={closeExportModal}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4">
              <div className="space-y-2.5">
                <label
                  className="flex items-start gap-2.5 rounded-xl border p-3 cursor-pointer"
                  style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
                >
                  <input
                    type="checkbox"
                    checked={exportIncludeLlm}
                    onChange={(e) => {
                      setExportIncludeLlm(e.target.checked);
                      setExportError("");
                    }}
                    className="w-4 h-4 mt-0.5 accent-[var(--accent-primary)] rounded shrink-0"
                  />
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-medium" style={{ color: "var(--text-primary)" }}>
                      Ключи нейросетей (Gemini и резервные провайдеры)
                    </div>
                    <div className="text-[12px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                      Все заполненные API-ключи ИИ и параметры моделей без ваших личных данных
                    </div>
                  </div>
                </label>

                <label
                  className="flex items-start gap-2.5 rounded-xl border p-3 cursor-pointer"
                  style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
                >
                  <input
                    type="checkbox"
                    checked={exportIncludeTg}
                    onChange={(e) => {
                      setExportIncludeTg(e.target.checked);
                      setExportError("");
                    }}
                    className="w-4 h-4 mt-0.5 accent-[var(--accent-primary)] rounded shrink-0"
                  />
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-medium" style={{ color: "var(--text-primary)" }}>
                      Настройки Telegram (бот и Chat ID)
                    </div>
                    <div className="text-[12px] mt-0.5" style={{ color: "var(--status-mid)" }}>
                      Не включайте при передаче файла другому человеку, иначе его уведомления пойдут в ваш чат.
                    </div>
                  </div>
                </label>

                <label
                  className="flex items-start gap-2.5 rounded-xl border p-3 cursor-pointer"
                  style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
                >
                  <input
                    type="checkbox"
                    checked={exportIncludeSettings}
                    onChange={(e) => {
                      setExportIncludeSettings(e.target.checked);
                      setExportError("");
                    }}
                    className="w-4 h-4 mt-0.5 accent-[var(--accent-primary)] rounded shrink-0"
                  />
                  <div className="min-w-0">
                    <div className="text-[13.5px] font-medium" style={{ color: "var(--text-primary)" }}>
                      Общие настройки ИИ (без резюме и личных данных)
                    </div>
                    <div className="text-[12px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                      Параметры роутера ИИ, лимиты доставки и сетевые таймауты из config.yaml
                    </div>
                  </div>
                </label>
              </div>

              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                    Пароль для шифрования
                  </label>
                  <button
                    type="button"
                    data-testid="btn-generate-passphrase"
                    onClick={handleGeneratePassphrase}
                    className="text-[12.5px] font-medium inline-flex items-center gap-1 hover:underline"
                    style={{ color: "var(--accent-soft-text)" }}
                  >
                    <RefreshCw size={12.5} strokeWidth={2} />
                    <span>Сгенерировать</span>
                  </button>
                </div>

                <div className="flex items-center gap-2">
                  <div
                    className="flex-1 h-9.5 px-3 rounded-xl border flex items-center gap-2"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  >
                    <input
                      data-testid="input-export-passphrase"
                      type={showExportPass ? "text" : "password"}
                      value={exportPassphrase}
                      onChange={(e) => {
                        setExportPassphrase(e.target.value);
                        setExportError("");
                        setCopiedExportPass(false);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          void handleExportBundle();
                        }
                      }}
                      placeholder="Придумайте пароль (минимум 4 символа)"
                      className="flex-1 min-w-0 bg-transparent text-[13px] font-mono-code outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => setShowExportPass((v) => !v)}
                      style={{ color: "var(--text-muted)" }}
                      aria-label={showExportPass ? "Скрыть пароль" : "Показать пароль"}
                    >
                      {showExportPass ? <EyeOff size={15} /> : <Eye size={15} />}
                    </button>
                  </div>

                  <button
                    type="button"
                    data-testid="btn-copy-export-passphrase"
                    onClick={() => void handleCopyExportPassphrase()}
                    disabled={!exportPassphrase.trim()}
                    className="btn-outline h-9.5 px-3 rounded-xl text-[12.5px] font-medium inline-flex items-center gap-1.5 shrink-0"
                    title="Скопировать пароль"
                  >
                    {copiedExportPass ? (
                      <Check size={14} strokeWidth={2.3} style={{ color: "var(--status-high)" }} />
                    ) : (
                      <Copy size={14} strokeWidth={1.9} />
                    )}
                    <span>{copiedExportPass ? "Скопирован" : "Копировать"}</span>
                  </button>
                </div>
              </div>

              {exportError && (
                <div
                  className="rounded-xl border px-3.5 py-2.5 text-[12.5px] flex items-center gap-2"
                  style={{
                    backgroundColor: "var(--status-danger-bg)",
                    borderColor: "var(--status-danger-border)",
                    color: "var(--status-danger)",
                  }}
                >
                  <AlertCircle size={15} strokeWidth={2} className="shrink-0" />
                  <span>{exportError}</span>
                </div>
              )}

              {exportDoneFilename && (
                <div
                  data-testid="export-success-banner"
                  className="rounded-xl border px-3.5 py-2.5 text-[12.5px] flex items-start gap-2"
                  style={{
                    backgroundColor: "var(--status-high-bg)",
                    borderColor: "var(--status-high-border)",
                    color: "var(--status-high)",
                  }}
                >
                  <ShieldCheck size={16} strokeWidth={2} className="shrink-0 mt-0.5" />
                  <span>
                    Файл <span className="font-mono-code font-semibold">{exportDoneFilename}</span> сохранён.
                    Передайте файл и пароль получателю отдельно (например, файл в одном сообщении, пароль в другом).
                  </span>
                </div>
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={closeExportModal}
                className="btn-outline h-9 px-4 rounded-xl text-[13px] font-medium"
              >
                Закрыть
              </button>
              <button
                type="button"
                data-testid="btn-confirm-export-keys"
                onClick={() => void handleExportBundle()}
                disabled={exporting || exportPassphrase.trim().length < 4}
                className="btn-primary h-9 px-4.5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5"
              >
                {exporting ? (
                  <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                ) : (
                  <Download size={14} strokeWidth={2} />
                )}
                <span>Скачать .otklik-keys</span>
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Модалка «Импорт ключей» */}
      {importModalOpen && (
        <div
          data-testid="modal-import-keys"
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) closeImportModal();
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
              <div>
                <h3 className="text-[16.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                  Импорт ключей
                </h3>
                <p className="text-[12.5px] mt-0.5" style={{ color: "var(--text-muted)" }}>
                  Выберите файл .otklik-keys и введите пароль для безопасной проверки состава
                </p>
              </div>
              <button
                type="button"
                onClick={closeImportModal}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4">
              {/* Зона выбора файла + drag-and-drop */}
              <div
                data-testid="import-dropzone"
                onClick={() => importFileInputRef.current?.click()}
                onDragOver={(e) => {
                  e.preventDefault();
                  setImportDragging(true);
                }}
                onDragLeave={() => setImportDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setImportDragging(false);
                  const dropped = e.dataTransfer.files?.[0] || null;
                  void handleSelectImportFile(dropped);
                }}
                className="rounded-xl border border-dashed px-4 py-3.5 cursor-pointer transition-colors flex items-center justify-between gap-3"
                style={{
                  backgroundColor: importDragging ? "var(--accent-soft)" : "var(--bg-canvas)",
                  borderColor: importDragging ? "var(--accent-primary)" : "var(--border-strong)",
                }}
              >
                <input
                  ref={importFileInputRef}
                  data-testid="input-import-file"
                  type="file"
                  accept=".otklik-keys,.json"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0] || null;
                    void handleSelectImportFile(f);
                    e.target.value = "";
                  }}
                />
                <div className="flex items-center gap-2.5 min-w-0">
                  <Upload size={17} strokeWidth={1.9} style={{ color: "var(--accent-soft-text)" }} className="shrink-0" />
                  <div className="min-w-0">
                    {importFileName ? (
                      <>
                        <div className="text-[13px] font-semibold font-mono-code truncate" style={{ color: "var(--text-primary)" }}>
                          {importFileName}
                        </div>
                        <div className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                          Файл выбран, нажмите чтобы заменить
                        </div>
                      </>
                    ) : (
                      <>
                        <div className="text-[13px] font-medium" style={{ color: "var(--text-primary)" }}>
                          Перетащите .otklik-keys сюда или нажмите для выбора
                        </div>
                        <div className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                          Поддерживаются файлы .otklik-keys и .json
                        </div>
                      </>
                    )}
                  </div>
                </div>
                <span className="btn-outline h-8 px-3 rounded-lg text-[12.5px] font-medium inline-flex items-center shrink-0">
                  Выбрать файл
                </span>
              </div>

              {/* Поле пароля + кнопка «Расшифровать и проверить» */}
              <div className="space-y-1.5">
                <label className="text-[12.5px] font-medium" style={{ color: "var(--text-secondary)" }}>
                  Пароль от файла
                </label>
                <div className="flex items-center gap-2">
                  <div
                    className="flex-1 h-9.5 px-3 rounded-xl border flex items-center gap-2"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  >
                    <input
                      data-testid="input-import-passphrase"
                      type={showImportPass ? "text" : "password"}
                      value={importPassphrase}
                      onChange={(e) => {
                        setImportPassphrase(e.target.value);
                        setImportError("");
                        setImportPreview(null);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          void handlePreviewBundle();
                        }
                      }}
                      placeholder="Введите пароль, который передал отправитель"
                      className="flex-1 min-w-0 bg-transparent text-[13px] font-mono-code outline-none"
                    />
                    <button
                      type="button"
                      onClick={() => setShowImportPass((v) => !v)}
                      style={{ color: "var(--text-muted)" }}
                      aria-label={showImportPass ? "Скрыть пароль" : "Показать пароль"}
                    >
                      {showImportPass ? <EyeOff size={15} /> : <Eye size={15} />}
                    </button>
                  </div>

                  <button
                    type="button"
                    data-testid="btn-preview-keys"
                    onClick={() => void handlePreviewBundle()}
                    disabled={previewing || !importContent.trim() || !importPassphrase.trim()}
                    className="btn-outline h-9.5 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5 shrink-0"
                  >
                    {previewing && <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />}
                    <span>Расшифровать и проверить</span>
                  </button>
                </div>
              </div>

              {importError && (
                <div
                  data-testid="import-error-banner"
                  className="rounded-xl border px-3.5 py-2.5 text-[12.5px] flex items-center gap-2"
                  style={{
                    backgroundColor: "var(--status-danger-bg)",
                    borderColor: "var(--status-danger-border)",
                    color: "var(--status-danger)",
                  }}
                >
                  <AlertCircle size={15} strokeWidth={2} className="shrink-0" />
                  <span>{importError}</span>
                </div>
              )}

              {/* Карточка предпросмотра состава файла после расшифровки */}
              {importPreview && (
                <div
                  data-testid="import-preview-card"
                  className="rounded-xl border p-4 space-y-3"
                  style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--status-high-border)" }}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div
                      className="inline-flex items-center gap-1.5 text-[13px] font-semibold"
                      style={{ color: "var(--status-high)" }}
                    >
                      <ShieldCheck size={15} strokeWidth={2.2} />
                      <span>Файл проверен и готов к загрузке</span>
                    </div>
                    <div className="text-[12px] tabular-nums" style={{ color: "var(--text-muted)" }}>
                      {importPreview.created_at ? formatBundleDate(importPreview.created_at) : ""}
                      {importPreview.app_version ? ` · v${importPreview.app_version}` : ""}
                    </div>
                  </div>

                  {importPreview.llm_providers.length > 0 && (
                    <div className="flex flex-wrap gap-1.5">
                      {importPreview.llm_providers.map((prov) => (
                        <span
                          key={prov.id}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border text-[12px] font-medium"
                          style={{
                            backgroundColor: "var(--bg-surface)",
                            borderColor: "var(--border-hairline)",
                            color: "var(--text-primary)",
                          }}
                        >
                          <span>{prov.label}:</span>
                          <span style={{ color: "var(--accent-soft-text)" }}>{formatKeyCountRu(prov.count)}</span>
                        </span>
                      ))}
                    </div>
                  )}

                  <div className="space-y-2 pt-0.5">
                    {importPreview.llm_providers.length > 0 && (
                      <label className="flex items-center gap-2 text-[13px] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={applyLlm}
                          onChange={(e) => setApplyLlm(e.target.checked)}
                          className="w-4 h-4 accent-[var(--accent-primary)] rounded"
                        />
                        <span style={{ color: "var(--text-primary)" }}>
                          Загрузить ключи нейросетей ({formatKeyCountRu(
                            importPreview.llm_providers.reduce((acc, p) => acc + p.count, 0),
                          )})
                        </span>
                      </label>
                    )}

                    {importPreview.has_telegram && (
                      <label className="flex items-start gap-2 text-[13px] cursor-pointer">
                        <input
                          type="checkbox"
                          data-testid="checkbox-import-telegram"
                          checked={applyTg}
                          onChange={(e) => setApplyTg(e.target.checked)}
                          className="w-4 h-4 mt-0.5 accent-[var(--accent-primary)] rounded"
                        />
                        <span style={{ color: "var(--text-primary)" }}>
                          Загрузить настройки Telegram{" "}
                          <span className="text-[12px]" style={{ color: "var(--status-mid)" }}>
                            (заменит вашего текущего бота и Chat ID)
                          </span>
                        </span>
                      </label>
                    )}

                    {importPreview.has_app_settings && (
                      <label className="flex items-center gap-2 text-[13px] cursor-pointer">
                        <input
                          type="checkbox"
                          data-testid="checkbox-import-settings"
                          checked={applySettings}
                          onChange={(e) => setApplySettings(e.target.checked)}
                          className="w-4 h-4 accent-[var(--accent-primary)] rounded"
                        />
                        <span style={{ color: "var(--text-primary)" }}>
                          Применить общие настройки ИИ и доставки
                        </span>
                      </label>
                    )}
                  </div>

                  <div className="text-[12px] pt-1 border-t" style={{ borderColor: "var(--border-hairline)", color: "var(--text-muted)" }}>
                    Ваше резюме, профиль, правила ИИ и база вакансий не изменятся.
                  </div>
                </div>
              )}
            </div>

            <div
              className="px-6 py-3.5 border-t flex items-center justify-end gap-2.5"
              style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
            >
              <button
                type="button"
                onClick={closeImportModal}
                className="btn-outline h-9 px-4 rounded-xl text-[13px] font-medium"
              >
                Отмена
              </button>
              <button
                type="button"
                data-testid="btn-confirm-import-keys"
                onClick={() => void handleImportBundle()}
                disabled={
                  importing ||
                  !importPreview ||
                  !(
                    (applyLlm && importPreview.llm_providers.length > 0) ||
                    (applyTg && importPreview.has_telegram) ||
                    (applySettings && importPreview.has_app_settings)
                  )
                }
                className="btn-primary h-9 px-5 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5"
              >
                {importing ? (
                  <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                ) : (
                  <Check size={14} strokeWidth={2.3} />
                )}
                <span>Загрузить ключи</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
