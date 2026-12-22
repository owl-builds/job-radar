import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Check,
  CheckCircle2,
  ExternalLink,
  Eye,
  EyeOff,
  FileKey2,
  FileText,
  KeyRound,
  Loader2,
  Play,
  ShieldCheck,
  Upload,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type {
  AiTaskSnapshot,
  GenderMode,
  GuiFormState,
  KeysBundleSummary,
  ProfessionDomain,
  TargetLanguage,
  TargetMarket,
  ThemeMode,
} from "../../api/types";
import { detectBrowserTzOffsetHours } from "../../utils/v4";
import { OtklikLogoMark, ThemeToggle } from "../layout/Sidebar";

interface OnboardingWizardProps {
  formState: GuiFormState;
  theme: ThemeMode;
  onChangeTheme: (next: ThemeMode) => void;
  canDismiss: boolean;
  onDismiss: () => void;
  onCompleted: () => void;
  onStateReloaded: () => Promise<void>;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
}

const MARKET_OPTIONS: {
  id: TargetMarket;
  language: TargetLanguage;
  label: string;
}[] = [
  { id: "ru", language: "ru", label: "РФ (русский)" },
  { id: "cis", language: "ru", label: "СНГ" },
  { id: "global_en", language: "en", label: "Международный (EN)" },
];

const DOMAIN_OPTIONS: { id: ProfessionDomain; label: string }[] = [
  { id: "it", label: "IT" },
  { id: "business_ved", label: "Бизнес и ВЭД" },
  { id: "general", label: "Общая" },
  { id: "creative", label: "Креатив" },
];

const GENDER_OPTIONS: { id: Exclude<GenderMode, "auto">; label: string }[] = [
  { id: "female", label: "Женский" },
  { id: "male", label: "Мужской" },
  { id: "neutral", label: "Нейтральный" },
];

export const OnboardingWizard: React.FC<OnboardingWizardProps> = ({
  formState,
  theme,
  onChangeTheme,
  canDismiss,
  onDismiss,
  onCompleted,
  onStateReloaded,
  onNotify,
}) => {
  const initialKey =
    formState.llm_providers?.find((p) => p.provider === "gemini")?.api_key || formState.api_key || "";
  const [step, setStep] = useState<1 | 2 | 3>(initialKey ? 2 : 1);

  // Шаг 1: ключ Gemini, инструкция и импорт .otklik-keys
  const [apiKey, setApiKey] = useState(initialKey);
  const [keyChecking, setKeyChecking] = useState(false);
  const [keyStatus, setKeyStatus] = useState<{ ok: boolean; text: string } | null>(null);
  const [keyGuideOpen, setKeyGuideOpen] = useState(false);

  const [bundleFormOpen, setBundleFormOpen] = useState(false);
  const [bundleFileName, setBundleFileName] = useState("");
  const [bundleContent, setBundleContent] = useState("");
  const [bundlePassphrase, setBundlePassphrase] = useState("");
  const [showBundlePass, setShowBundlePass] = useState(false);
  const [bundlePreview, setBundlePreview] = useState<KeysBundleSummary | null>(null);
  const [bundleLoading, setBundleLoading] = useState(false);
  const [bundleError, setBundleError] = useState("");
  const bundleFileRef = useRef<HTMLInputElement>(null);

  // Шаг 2: резюме + рынок, сфера и род для писем
  const [dragActive, setDragActive] = useState(false);
  const [uploadedFileMeta, setUploadedFileMeta] = useState<{ name: string; sizeKb: number } | null>(null);
  const [manualEditOpen, setManualEditOpen] = useState(false);
  const [wishes, setWishes] = useState(formState.custom_instructions || "");
  const [aiTask, setAiTask] = useState<AiTaskSnapshot | null>(null);
  const [parsedProfile, setParsedProfile] = useState<GuiFormState>(formState);
  const [targetMarket, setTargetMarket] = useState<TargetMarket>(formState.target_market || "ru");
  const [targetLanguage, setTargetLanguage] = useState<TargetLanguage>(
    formState.target_language || formState.language || "ru",
  );
  const [professionDomain, setProfessionDomain] = useState<ProfessionDomain>(
    formState.profession_domain || "general",
  );
  const [genderMode, setGenderMode] = useState<GenderMode>(formState.gender_mode || "auto");
  const [presetApplying, setPresetApplying] = useState(false);
  const [presetNote, setPresetNote] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Шаг 3: запуск первого поиска
  const [searchStarted, setSearchStarted] = useState(false);
  const [searchRunning, setSearchRunning] = useState(false);
  const [searchLogTail, setSearchLogTail] = useState("");

  const pollTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setParsedProfile(formState);
  }, [formState.profile_id]);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!keyGuideOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setKeyGuideOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [keyGuideOpen]);

  const handleTestKey = async () => {
    const cleanKey = apiKey.trim();
    if (!cleanKey) {
      setKeyStatus({ ok: false, text: "Вставьте API-ключ Google Gemini." });
      return;
    }
    setKeyChecking(true);
    setKeyStatus(null);
    try {
      const res = await api.testLlm({
        provider: "gemini",
        api_key: cleanKey,
        model: formState.model || "gemini-3.5-flash-lite",
      });
      if (res.ok) {
        const nextProviders = [...(formState.llm_providers || [])];
        if (nextProviders.length > 0) {
          nextProviders[0] = {
            ...nextProviders[0],
            provider: "gemini",
            api_key: cleanKey,
            model: res.auto_switched_model || res.model || nextProviders[0].model,
            enabled: true,
          };
        }
        await api.saveState(
          {
            ...formState,
            api_key: cleanKey,
            model: res.auto_switched_model || res.model || formState.model,
            llm_providers: nextProviders,
            tz_offset_hours: detectBrowserTzOffsetHours(),
          },
          formState.profile_id,
        );
        await onStateReloaded();
        setKeyStatus({
          ok: true,
          text: `Подключено (${res.auto_switched_model || res.model || "Gemini"}, ${res.latency_ms ?? 0} мс)`,
        });
      } else {
        setKeyStatus({ ok: false, text: res.error || "Ключ не прошёл проверку" });
      }
    } catch (err) {
      setKeyStatus({ ok: false, text: err instanceof Error ? err.message : "Ошибка проверки ключа" });
    } finally {
      setKeyChecking(false);
    }
  };

  const handleSelectBundleFile = async (file: File | null) => {
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      setBundleError("Файл слишком большой (максимум 2 МБ)");
      return;
    }
    try {
      const content = await file.text();
      setBundleFileName(file.name);
      setBundleContent(content);
      setBundlePreview(null);
      setBundleError("");
    } catch {
      setBundleError("Не удалось прочитать выбранный файл");
    }
  };

  const handlePreviewAndImportBundle = async () => {
    if (!bundleContent.trim()) {
      setBundleError("Выберите файл .otklik-keys");
      return;
    }
    if (!bundlePassphrase.trim()) {
      setBundleError("Введите пароль от файла ключей");
      return;
    }
    setBundleLoading(true);
    setBundleError("");
    try {
      let summary = bundlePreview;
      if (!summary) {
        const prevRes = await api.previewKeysBundle({
          content: bundleContent,
          passphrase: bundlePassphrase,
        });
        summary = prevRes.summary;
        setBundlePreview(summary);
      }
      const impRes = await api.importKeysBundle({
        content: bundleContent,
        passphrase: bundlePassphrase,
        apply_llm_keys: (summary.llm_providers?.length || 0) > 0,
        apply_telegram: Boolean(summary.has_telegram),
        apply_app_settings: Boolean(summary.has_app_settings),
      });
      await onStateReloaded();
      const loadedCount = impRes.applied?.llm_keys_count ?? 0;
      setKeyStatus({
        ok: true,
        text:
          loadedCount > 0
            ? `Файл ключей подключён (загружено ключей ИИ: ${loadedCount})`
            : "Файл ключей успешно подключён",
      });
      setBundleFormOpen(false);
      setBundlePassphrase("");
      setBundleContent("");
      onNotify("Ключи из файла .otklik-keys подключены", "success");
    } catch (err) {
      setBundleError(err instanceof Error ? err.message : "Неверный пароль или файл повреждён");
    } finally {
      setBundleLoading(false);
    }
  };

  const applyPresetQuietly = async (
    nextMarket: TargetMarket,
    nextLang: TargetLanguage,
    nextDomain: ProfessionDomain,
  ) => {
    setPresetApplying(true);
    try {
      const res = await api.applyMarketPreset({
        target_market: nextMarket,
        target_language: nextLang,
        profession_domain: nextDomain,
        profile_id: parsedProfile.profile_id,
      });
      if (res.enabled_sources) {
        const activeCount = Object.values(res.enabled_sources).filter(Boolean).length;
        setParsedProfile((prev) => ({
          ...prev,
          enabled_sources: res.enabled_sources,
          target_market: nextMarket,
          target_language: nextLang,
          profession_domain: nextDomain,
          language: nextLang,
        }));
        setPresetNote(`Подключено площадок по пресету: ${activeCount}`);
      }
    } catch {
      // Если бэкенд ещё не применил пресет, сохраним выбранные поля вместе с формой на шаге 2
    } finally {
      setPresetApplying(false);
    }
  };

  const handleSelectMarket = (m: TargetMarket, lang: TargetLanguage) => {
    setTargetMarket(m);
    setTargetLanguage(lang);
    void applyPresetQuietly(m, lang, professionDomain);
  };

  const handleSelectDomain = (d: ProfessionDomain) => {
    setProfessionDomain(d);
    void applyPresetQuietly(targetMarket, targetLanguage, d);
  };

  const handleResumeFile = async (file: File) => {
    setUploadedFileMeta({ name: file.name, sizeKb: Math.max(1, Math.round(file.size / 1024)) });
    try {
      const buf = await file.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let binary = "";
      for (let i = 0; i < bytes.length; i += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      }
      const start = await api.startAiSetup({
        filename: file.name,
        content_b64: btoa(binary),
        custom_instructions: wishes,
        language: targetLanguage,
        verify_channels: true,
      });

      setAiTask({
        task_id: start.task_id,
        status: "running",
        percent: 12,
        stage: "Читаю резюме...",
        steps: [],
        result: null,
        error: "",
      });

      if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = window.setInterval(async () => {
        try {
          const snap = await api.getAiSetupStatus(start.task_id);
          setAiTask(snap);
          if (snap.status === "done") {
            if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
            const resultState = (snap.result as { state?: GuiFormState } | null)?.state;
            if (resultState) {
              setParsedProfile((prev) => ({
                ...resultState,
                enabled_sources: prev.enabled_sources || resultState.enabled_sources,
              }));
            }
            await onStateReloaded();
            onNotify("Резюме разобрано и профиль настроен", "success");
          } else if (snap.status === "error") {
            if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
            onNotify(snap.error || "Не удалось разобрать резюме", "error");
          }
        } catch {
          if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
        }
      }, 900);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка загрузки файла", "error");
    }
  };

  const handleConfirmStep2AndSearch = async () => {
    let presetSources = parsedProfile.enabled_sources;
    try {
      const presetRes = await api.applyMarketPreset({
        target_market: targetMarket,
        target_language: targetLanguage,
        profession_domain: professionDomain,
        profile_id: parsedProfile.profile_id,
      });
      if (presetRes.enabled_sources) {
        presetSources = presetRes.enabled_sources;
      }
    } catch {
      // продолжаем сохранение профиля даже если market-preset вернул ошибку
    }

    try {
      const nextState: GuiFormState = {
        ...parsedProfile,
        custom_instructions: wishes || parsedProfile.custom_instructions,
        target_market: targetMarket,
        target_language: targetLanguage,
        language: targetLanguage,
        profession_domain: professionDomain,
        gender_mode: genderMode,
        enabled_sources: presetSources,
        tz_offset_hours: detectBrowserTzOffsetHours(),
      };
      setParsedProfile(nextState);
      await api.saveState(nextState, parsedProfile.profile_id);
      await onStateReloaded();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Ошибка сохранения профиля", "error");
      return;
    }
    setStep(3);
  };

  const handleStartFirstSearch = async () => {
    setSearchStarted(true);
    setSearchRunning(true);
    setSearchLogTail("Собираем свежие вакансии с подключённых площадок...");
    try {
      await api.runPipeline({ profile_id: parsedProfile.profile_id });
      if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = window.setInterval(async () => {
        try {
          const res = await api.getLogs();
          const last = res.logs[res.logs.length - 1] || "";
          if (last) setSearchLogTail(last);
          if (!res.running) {
            if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
            setSearchRunning(false);
            onNotify("Первый поиск завершён", "success");
          }
        } catch {
          if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
          setSearchRunning(false);
        }
      }, 1500);
    } catch (err) {
      setSearchRunning(false);
      onNotify(err instanceof Error ? err.message : "Не удалось запустить поиск", "error");
    }
  };

  const previewSkills = (parsedProfile.must_have?.length
    ? parsedProfile.must_have
    : parsedProfile.skill_tiers?.hands_on_experience || []
  ).slice(0, 5);

  const contactsSummary = [
    parsedProfile.email ? "email" : "",
    parsedProfile.telegram_contact ? "Telegram" : "",
  ]
    .filter(Boolean)
    .join(" и ");

  return (
    <div
      data-testid="onboarding-wizard"
      className="h-screen w-screen overflow-y-auto flex flex-col"
      style={{ backgroundColor: "var(--bg-sidebar)" }}
    >
      {/* Шапка с Отклик и День | Ночь */}
      <header
        className="h-15 px-8 border-b flex items-center justify-between shrink-0"
        style={{
          backgroundColor: "var(--bg-surface)",
          borderColor: "var(--border-hairline)",
        }}
      >
        <div className="flex items-center gap-2.5">
          <OtklikLogoMark size={28} />
          <span className="text-[17px] font-bold tracking-[-0.02em]" style={{ color: "var(--text-primary)" }}>
            Отклик
          </span>
        </div>

        <div className="flex items-center gap-3">
          <ThemeToggle theme={theme} onChangeTheme={onChangeTheme} />
          {canDismiss && (
            <button
              type="button"
              onClick={onDismiss}
              className="btn-outline h-8 w-8 rounded-lg inline-flex items-center justify-center"
              style={{ color: "var(--text-muted)" }}
              aria-label="Закрыть мастер"
            >
              <X size={15} strokeWidth={1.9} />
            </button>
          )}
        </div>
      </header>

      {/* Центральная карточка */}
      <div className="flex-1 flex items-center justify-center px-6 py-4">
        <div
          className="w-full max-w-[860px] rounded-2xl border p-6 space-y-4.5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-studio)",
          }}
        >
          <h1 className="text-[22px] font-bold tracking-[-0.02em]" style={{ color: "var(--text-primary)" }}>
            Добро пожаловать в Отклик
          </h1>

          {/* Полоса из 3 шагов */}
          <div
            className="rounded-xl border px-4 py-2.5 flex flex-wrap items-center justify-between gap-3 text-[13px] font-medium"
            style={{
              backgroundColor: "var(--bg-studio)",
              borderColor: "var(--border-studio)",
            }}
          >
            {(
              [
                { num: 1 as const, label: "Шаг 1. Подключить ИИ" },
                { num: 2 as const, label: "Шаг 2. Резюме и параметры" },
                { num: 3 as const, label: "Шаг 3. Найти вакансии" },
              ] as const
            ).map((s, idx) => {
              const done = step > s.num;
              const current = step === s.num;
              return (
                <React.Fragment key={s.num}>
                  <button
                    type="button"
                    onClick={() => setStep(s.num)}
                    className="inline-flex items-center gap-2 transition-opacity hover:opacity-90"
                    style={{
                      color: done
                        ? "var(--status-high)"
                        : current
                          ? "var(--accent-soft-text)"
                          : "var(--text-muted)",
                      fontWeight: current || done ? 600 : 500,
                    }}
                  >
                    <span
                      className="w-5 h-5 rounded-full flex items-center justify-center shrink-0"
                      style={{
                        backgroundColor: done
                          ? "var(--status-high-solid)"
                          : current
                            ? "var(--accent-primary)"
                            : "transparent",
                        border: done || current ? "none" : "1.5px solid var(--border-strong)",
                        color: "#FFFFFF",
                      }}
                    >
                      {done ? (
                        <Check size={12} strokeWidth={2.6} />
                      ) : current ? (
                        <span className="w-2 h-2 rounded-full bg-white" />
                      ) : null}
                    </span>
                    <span>{s.label}</span>
                  </button>
                  {idx < 2 && (
                    <div
                      className="hidden md:block flex-1 h-px max-w-[48px]"
                      style={{ backgroundColor: "var(--border-hairline)" }}
                    />
                  )}
                </React.Fragment>
              );
            })}
          </div>

          {/* Шаг 1: Явное подключение ИИ (файл ключей или бесплатный ключ) */}
          {step === 1 && (
            <div className="space-y-4">
              <div>
                <h2 className="text-[19px] font-bold" style={{ color: "var(--text-primary)" }}>
                  Подключите ИИ для оценки вакансий и писем
                </h2>
                <p className="text-[13.5px] mt-1" style={{ color: "var(--text-secondary)" }}>
                  Выберите удобный способ: загрузите готовый файл ключей или вставьте бесплатный ключ Google Gemini.
                </p>
              </div>

              {/* Вариант А: Загрузить файл ключей (.otklik-keys) */}
              <div
                className="rounded-xl border p-4 space-y-3"
                style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
              >
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <div
                      className="w-9 h-9 rounded-xl flex items-center justify-center shrink-0"
                      style={{ backgroundColor: "var(--accent-soft)", color: "var(--accent-soft-text)" }}
                    >
                      <FileKey2 size={17} strokeWidth={1.9} />
                    </div>
                    <div className="min-w-0">
                      <div className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                        Есть файл ключей от знакомого или со старого ПК?
                      </div>
                      <div className="text-[12.5px]" style={{ color: "var(--text-secondary)" }}>
                        Подключает нейросети за 10 секунд без регистрации в Google AI Studio
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    data-testid="onboarding-btn-import-bundle"
                    onClick={() => setBundleFormOpen((v) => !v)}
                    className="btn-primary h-9.5 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                  >
                    <Upload size={14} strokeWidth={2} />
                    <span>Загрузить файл ключей (.otklik-keys)</span>
                  </button>
                </div>

                {bundleFormOpen && (
                  <div
                    className="rounded-xl border p-3.5 space-y-3 animate-fade-up"
                    style={{ backgroundColor: "var(--bg-surface)", borderColor: "var(--border-hairline)" }}
                  >
                    <input
                      ref={bundleFileRef}
                      type="file"
                      accept=".otklik-keys,.json"
                      className="hidden"
                      onChange={(e) => {
                        void handleSelectBundleFile(e.target.files?.[0] || null);
                        e.target.value = "";
                      }}
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => bundleFileRef.current?.click()}
                        className="btn-outline h-9 px-3.5 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                      >
                        <Upload size={13.5} strokeWidth={1.9} />
                        <span>{bundleFileName || "Выбрать файл .otklik-keys"}</span>
                      </button>

                      <div
                        className="flex-1 min-w-[200px] h-9 px-3 rounded-xl border flex items-center gap-2"
                        style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                      >
                        <input
                          type={showBundlePass ? "text" : "password"}
                          value={bundlePassphrase}
                          onChange={(e) => {
                            setBundlePassphrase(e.target.value);
                            setBundleError("");
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") {
                              e.preventDefault();
                              void handlePreviewAndImportBundle();
                            }
                          }}
                          placeholder="Пароль от файла ключей"
                          className="flex-1 min-w-0 bg-transparent text-[13px] font-mono-code outline-none"
                        />
                        <button
                          type="button"
                          onClick={() => setShowBundlePass((v) => !v)}
                          style={{ color: "var(--text-muted)" }}
                          aria-label={showBundlePass ? "Скрыть пароль" : "Показать пароль"}
                        >
                          {showBundlePass ? <EyeOff size={14} /> : <Eye size={14} />}
                        </button>
                      </div>

                      <button
                        type="button"
                        onClick={() => void handlePreviewAndImportBundle()}
                        disabled={bundleLoading || !bundleContent || !bundlePassphrase.trim()}
                        className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold inline-flex items-center gap-1.5 shrink-0"
                      >
                        {bundleLoading ? (
                          <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />
                        ) : (
                          <ShieldCheck size={14} strokeWidth={2} />
                        )}
                        <span>Подключить</span>
                      </button>
                    </div>

                    {bundleError && (
                      <div
                        className="text-[12.5px] flex items-center gap-1.5"
                        style={{ color: "var(--status-danger)" }}
                      >
                        <AlertCircle size={14} strokeWidth={2} className="shrink-0" />
                        <span>{bundleError}</span>
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Вариант Б: Вставить бесплатный ключ Google Gemini */}
              <div
                className="rounded-xl border p-4 space-y-3"
                style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span
                    className="text-[14px] font-semibold inline-flex items-center gap-1.5"
                    style={{ color: "var(--text-primary)" }}
                  >
                    <KeyRound size={15} strokeWidth={1.85} style={{ color: "var(--accent-primary)" }} />
                    <span>Или вставьте бесплатный ключ Google Gemini</span>
                  </span>
                  <button
                    type="button"
                    data-testid="onboarding-btn-key-guide"
                    onClick={() => setKeyGuideOpen(true)}
                    className="h-8 px-3 rounded-lg border text-[12.5px] font-semibold inline-flex items-center gap-1.5 transition-opacity hover:opacity-90"
                    style={{
                      backgroundColor: "var(--accent-soft)",
                      borderColor: "var(--accent-soft-border)",
                      color: "var(--accent-soft-text)",
                    }}
                  >
                    <BookOpen size={13} strokeWidth={2} />
                    <span>Как получить ключ за 1 минуту</span>
                  </button>
                </div>

                <div className="flex gap-2.5">
                  <input
                    type="password"
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Вставьте ключ Google AI Studio (можно несколько через запятую)"
                    className="flex-1 h-10 px-3.5 rounded-xl border text-[13px] font-mono-code outline-none"
                    style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                  />
                  <button
                    type="button"
                    onClick={() => void handleTestKey()}
                    disabled={keyChecking || !apiKey.trim()}
                    className="btn-outline h-10 px-4 rounded-xl text-[13.5px] font-medium inline-flex items-center gap-1.5 shrink-0"
                  >
                    {keyChecking && <Loader2 size={14} strokeWidth={2} className="animate-spin" />}
                    <span>Проверить ключ</span>
                  </button>
                </div>
              </div>

              {keyStatus && (
                <div
                  className="px-3.5 py-2.5 rounded-xl border text-[13px] font-medium"
                  style={{
                    backgroundColor: keyStatus.ok ? "var(--status-high-bg)" : "var(--status-danger-bg)",
                    borderColor: keyStatus.ok ? "var(--status-high-border)" : "var(--status-danger-border)",
                    color: keyStatus.ok ? "var(--status-high)" : "var(--status-danger)",
                  }}
                >
                  {keyStatus.text}
                </div>
              )}

              {/* Компактная полоса выбора рынка, сферы и рода писем прямо на Шаге 1 */}
              <div
                data-testid="onboarding-step1-market-gender"
                className="rounded-xl border p-3.5 space-y-2"
                style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
              >
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  <div className="space-y-1.5">
                    <div className="text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      Рынок и язык
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {MARKET_OPTIONS.map((opt) => {
                        const active = targetMarket === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-market={opt.id}
                            onClick={() => handleSelectMarket(opt.id, opt.language)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      <span>Сфера работы</span>
                      {presetApplying && <Loader2 size={11.5} className="animate-spin" />}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {DOMAIN_OPTIONS.map((opt) => {
                        const active = professionDomain === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-domain={opt.id}
                            onClick={() => handleSelectDomain(opt.id)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <div className="text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      Род для писем
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {GENDER_OPTIONS.map((opt) => {
                        const active = genderMode === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-gender={opt.id}
                            onClick={() => setGenderMode(opt.id)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              </div>

              <div className="flex justify-center pt-1">
                <button
                  type="button"
                  onClick={() => setStep(2)}
                  className="btn-primary h-11 px-7 rounded-xl text-[14px] font-semibold inline-flex items-center gap-2"
                >
                  <span>Далее: загрузить резюме</span>
                  <ArrowRight size={16} strokeWidth={2} />
                </button>
              </div>
            </div>
          )}

          {/* Шаг 2: Резюме + Рынок/Язык + Сфера + Род для писем */}
          {step === 2 && (
            <div className="space-y-4">
              <div>
                <h2 className="text-[19px] font-bold" style={{ color: "var(--text-primary)" }}>
                  Загрузите ваше резюме и выберите направление
                </h2>
                <p className="text-[13px] mt-0.5" style={{ color: "var(--text-secondary)" }}>
                  ИИ распознает опыт, подберёт площадки под вашу сферу и настроит стиль писем
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
                {/* Левая зона перетаскивания */}
                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragActive(true);
                  }}
                  onDragLeave={() => setDragActive(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragActive(false);
                    const f = e.dataTransfer.files?.[0];
                    if (f) void handleResumeFile(f);
                  }}
                  onClick={() => fileInputRef.current?.click()}
                  className="rounded-2xl border-2 border-dashed p-5 flex flex-col items-center justify-center text-center cursor-pointer transition-colors space-y-2 min-h-[200px]"
                  style={{
                    backgroundColor: dragActive ? "var(--accent-soft)" : "var(--bg-studio)",
                    borderColor: dragActive ? "var(--accent-primary)" : "var(--border-strong)",
                  }}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".pdf,.docx,.md,.txt"
                    className="hidden"
                    onChange={(e) => {
                      const f = e.target.files?.[0];
                      if (f) void handleResumeFile(f);
                    }}
                  />

                  <div className="relative">
                    <FileText size={38} strokeWidth={1.5} style={{ color: "var(--text-muted)" }} />
                    {(uploadedFileMeta || parsedProfile.bio?.trim()) && (
                      <span
                        className="w-5 h-5 rounded-full flex items-center justify-center absolute -bottom-1 -right-1 text-white"
                        style={{ backgroundColor: "var(--status-high-solid)" }}
                      >
                        <Check size={12} strokeWidth={2.8} />
                      </span>
                    )}
                  </div>

                  <div className="text-[13.5px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Перетащите файл PDF или Word (.docx) сюда
                  </div>

                  {aiTask && aiTask.status === "running" ? (
                    <div className="w-full max-w-[240px] space-y-1.5 pt-1">
                      <div
                        className="text-[12.5px] font-medium flex items-center justify-center gap-1.5"
                        style={{ color: "var(--accent-soft-text)" }}
                      >
                        <Loader2 size={13.5} strokeWidth={2} className="animate-spin" />
                        <span>{aiTask.stage}</span>
                      </div>
                      <div className="h-1.5 rounded-full overflow-hidden" style={{ backgroundColor: "var(--bg-subtle)" }}>
                        <div
                          className="h-full rounded-full transition-all"
                          style={{ width: `${aiTask.percent}%`, backgroundColor: "var(--accent-primary)" }}
                        />
                      </div>
                    </div>
                  ) : uploadedFileMeta ? (
                    <div className="space-y-0.5">
                      <div
                        className="text-[13px] font-semibold inline-flex items-center gap-1"
                        style={{ color: "var(--status-high)" }}
                      >
                        <span>{uploadedFileMeta.name} загружен</span>
                        <Check size={13} strokeWidth={2.4} />
                      </div>
                      <div className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                        {uploadedFileMeta.name.split(".").pop()?.toUpperCase()} · {uploadedFileMeta.sizeKb} КБ
                      </div>
                      <div className="pt-0.5 text-[12.5px] font-medium" style={{ color: "var(--accent-soft-text)" }}>
                        Заменить файл
                      </div>
                    </div>
                  ) : parsedProfile.bio?.trim() ? (
                    <div className="space-y-0.5">
                      <div
                        className="text-[13px] font-semibold inline-flex items-center gap-1"
                        style={{ color: "var(--status-high)" }}
                      >
                        <span>Профиль уже заполнен</span>
                        <Check size={13} strokeWidth={2.4} />
                      </div>
                      <div className="text-[12.5px] font-medium" style={{ color: "var(--accent-soft-text)" }}>
                        Загрузить новый файл
                      </div>
                    </div>
                  ) : (
                    <div className="text-[12.5px]" style={{ color: "var(--text-muted)" }}>
                      или нажмите, чтобы выбрать файл на компьютере
                    </div>
                  )}
                </div>

                {/* Правая карточка «Вот кого мы будем искать для вас» */}
                <div
                  className="rounded-2xl border p-4 flex flex-col justify-between space-y-3"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="space-y-2.5">
                    <h3 className="text-[14px] font-bold" style={{ color: "var(--text-primary)" }}>
                      Вот кого мы будем искать для вас:
                    </h3>

                    {!manualEditOpen ? (
                      <div className="space-y-2 text-[12.5px]">
                        <div className="grid grid-cols-[112px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Роль:</span>
                          <span
                            className="px-2.5 py-1 rounded-lg border font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {parsedProfile.profile_name || "Укажем после загрузки"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[112px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Формат:</span>
                          <span
                            className="px-2.5 py-1 rounded-lg border font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {parsedProfile.remote_only ? "Удалённо из дома" : "Удалёнка, гибрид или офис"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[112px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Навыки:</span>
                          <span
                            className="px-2.5 py-1 rounded-lg border font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                            title={previewSkills.join(", ")}
                          >
                            {previewSkills.length > 0 ? previewSkills.join(", ") : "Определятся из резюме"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[112px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Контакты:</span>
                          <span
                            className="px-2.5 py-1 rounded-lg border font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {contactsSummary ? `${contactsSummary} подтянуты` : "Можно добавить вручную"}
                          </span>
                        </div>
                      </div>
                    ) : (
                      <div className="space-y-2 text-[12.5px]">
                        <input
                          value={parsedProfile.profile_name}
                          onChange={(e) => setParsedProfile({ ...parsedProfile, profile_name: e.target.value })}
                          placeholder="Целевая роль"
                          className="w-full h-8 px-2.5 rounded-lg border outline-none"
                          style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                        />
                        <select
                          value={parsedProfile.remote_only ? "remote" : "any"}
                          onChange={(e) =>
                            setParsedProfile({ ...parsedProfile, remote_only: e.target.value === "remote" })
                          }
                          className="w-full h-8 px-2.5 rounded-lg border"
                          style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                        >
                          <option value="remote">Удалённо из дома</option>
                          <option value="any">Удалёнка, гибрид или офис</option>
                        </select>
                        <input
                          value={parsedProfile.email || ""}
                          onChange={(e) => setParsedProfile({ ...parsedProfile, email: e.target.value })}
                          placeholder="Email для писем"
                          className="w-full h-8 px-2.5 rounded-lg border outline-none"
                          style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                        />
                        <input
                          value={parsedProfile.telegram_contact || ""}
                          onChange={(e) => setParsedProfile({ ...parsedProfile, telegram_contact: e.target.value })}
                          placeholder="Telegram (@username)"
                          className="w-full h-8 px-2.5 rounded-lg border outline-none"
                          style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                        />
                        <input
                          value={wishes}
                          onChange={(e) => setWishes(e.target.value)}
                          placeholder="Пожелания (например: только удалённо, без командировок)"
                          className="w-full h-8 px-2.5 rounded-lg border outline-none"
                          style={{ backgroundColor: "var(--bg-letter)", borderColor: "var(--border-hairline)" }}
                        />
                      </div>
                    )}
                  </div>

                  <div>
                    <button
                      type="button"
                      onClick={() => setManualEditOpen((v) => !v)}
                      className="text-[12.5px] font-medium hover:underline"
                      style={{ color: "var(--accent-soft-text)" }}
                    >
                      {manualEditOpen ? "Готово" : "Изменить вручную"}
                    </button>
                  </div>
                </div>
              </div>

              {/* Блок выбора Рынка, Сферы и Рода для писем */}
              <div
                className="rounded-xl border p-3.5 space-y-2.5"
                style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
              >
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                  {/* Рынок и язык */}
                  <div className="space-y-1.5">
                    <div className="text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      Рынок и язык
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {MARKET_OPTIONS.map((opt) => {
                        const active = targetMarket === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-market={opt.id}
                            onClick={() => handleSelectMarket(opt.id, opt.language)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Сфера (вызывает market-preset) */}
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      <span>Сфера работы</span>
                      {presetApplying && <Loader2 size={11.5} className="animate-spin" />}
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {DOMAIN_OPTIONS.map((opt) => {
                        const active = professionDomain === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-domain={opt.id}
                            onClick={() => handleSelectDomain(opt.id)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Род для писем */}
                  <div className="space-y-1.5">
                    <div className="text-[12px] font-semibold" style={{ color: "var(--text-secondary)" }}>
                      Род для писем
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {GENDER_OPTIONS.map((opt) => {
                        const active = genderMode === opt.id;
                        return (
                          <button
                            key={opt.id}
                            type="button"
                            data-onboarding-gender={opt.id}
                            onClick={() => setGenderMode(opt.id)}
                            className="h-7.5 px-2.5 rounded-lg border text-[12px] font-medium transition-colors"
                            style={{
                              backgroundColor: active ? "var(--accent-soft)" : "var(--bg-surface)",
                              borderColor: active ? "var(--accent-soft-border)" : "var(--border-hairline)",
                              color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                            }}
                          >
                            {opt.label}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>

                {presetNote && (
                  <div className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                    {presetNote} (непрофильные площадки отключены автоматически)
                  </div>
                )}
              </div>

              <div className="flex items-center justify-center gap-3 pt-1">
                <button
                  type="button"
                  onClick={() => setStep(1)}
                  className="btn-outline h-10.5 px-4 rounded-xl text-[13.5px] font-medium inline-flex items-center gap-1.5"
                >
                  <ArrowLeft size={15} strokeWidth={1.85} />
                  <span>Назад</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleConfirmStep2AndSearch()}
                  className="btn-primary h-10.5 px-7 rounded-xl text-[14px] font-semibold inline-flex items-center gap-2"
                >
                  <span>Всё верно - найти первые вакансии</span>
                  <ArrowRight size={16} strokeWidth={2} />
                </button>
              </div>
            </div>
          )}

          {/* Шаг 3: Запуск поиска */}
          {step === 3 && (
            <div className="space-y-5 text-center py-4">
              <div
                className="w-16 h-16 rounded-full mx-auto flex items-center justify-center"
                style={{
                  backgroundColor: searchStarted && !searchRunning ? "var(--status-high-bg)" : "var(--accent-soft)",
                  color: searchStarted && !searchRunning ? "var(--status-high)" : "var(--accent-primary)",
                }}
              >
                {searchRunning ? (
                  <Loader2 size={26} strokeWidth={2} className="animate-spin" />
                ) : searchStarted ? (
                  <CheckCircle2 size={30} strokeWidth={1.9} />
                ) : (
                  <Play size={24} strokeWidth={1.9} />
                )}
              </div>

              <div className="space-y-1.5">
                <h2 className="text-[20px] font-bold" style={{ color: "var(--text-primary)" }}>
                  {searchRunning
                    ? "Ищем подходящие вакансии..."
                    : searchStarted
                      ? "Первая подборка готова"
                      : "Всё готово к первому запуску"}
                </h2>
                <p className="text-[13.5px] max-w-lg mx-auto" style={{ color: "var(--text-secondary)" }}>
                  {searchLogTail ||
                    "Отклик проверит подключённые площадки, отсеет неподходящие варианты и подготовит черновики писем."}
                </p>
              </div>

              <div className="flex items-center justify-center gap-3 pt-1">
                {!searchStarted ? (
                  <>
                    <button
                      type="button"
                      onClick={() => setStep(2)}
                      className="btn-outline h-11 px-4 rounded-xl text-[13.5px] font-medium"
                    >
                      Назад
                    </button>
                    <button
                      type="button"
                      onClick={() => void handleStartFirstSearch()}
                      className="btn-primary h-11 px-7 rounded-xl text-[14px] font-semibold inline-flex items-center gap-2"
                    >
                      <Play size={15} strokeWidth={2} />
                      <span>Найти первые вакансии</span>
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    onClick={onCompleted}
                    className="btn-primary h-11 px-7 rounded-xl text-[14px] font-semibold"
                  >
                    Перейти во Входящие
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Модалка инструкции «Как получить ключ за 1 минуту» */}
      {keyGuideOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setKeyGuideOpen(false);
          }}
        >
          <div
            className="w-full max-w-[520px] rounded-2xl border overflow-hidden"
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
              <h3 className="text-[16px] font-semibold" style={{ color: "var(--text-primary)" }}>
                Как получить бесплатный ключ Google Gemini за 1 минуту
              </h3>
              <button
                type="button"
                onClick={() => setKeyGuideOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть"
              >
                <X size={17} />
              </button>
            </div>

            <div className="p-6 space-y-4 text-[13.5px]" style={{ color: "var(--text-primary)" }}>
              <ol className="list-decimal list-inside space-y-2.5 leading-relaxed">
                <li>Откройте Google AI Studio и войдите в обычный Google-аккаунт.</li>
                <li>Нажмите Create API key и скопируйте созданную строку ключа.</li>
                <li>Вставьте ключ в поле в Отклике и нажмите «Проверить ключ».</li>
              </ol>

              <div className="flex items-center justify-between gap-3 pt-1">
                <a
                  href="https://aistudio.google.com/apikey"
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn-primary h-9.5 px-4 rounded-xl text-[13.5px] font-semibold inline-flex items-center gap-1.5"
                >
                  <span>Открыть aistudio.google.com</span>
                  <ExternalLink size={14} strokeWidth={2} />
                </a>
                <button
                  type="button"
                  onClick={() => setKeyGuideOpen(false)}
                  className="btn-outline h-9.5 px-4 rounded-xl text-[13px] font-medium"
                >
                  Понятно
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
