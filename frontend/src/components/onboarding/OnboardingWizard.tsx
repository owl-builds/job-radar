import React, { useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ExternalLink,
  FileText,
  KeyRound,
  Loader2,
  Play,
  X,
} from "lucide-react";
import { api } from "../../api/client";
import type { AiTaskSnapshot, GuiFormState, ThemeMode } from "../../api/types";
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

  // Шаг 1
  const [apiKey, setApiKey] = useState(initialKey);
  const [keyChecking, setKeyChecking] = useState(false);
  const [keyStatus, setKeyStatus] = useState<{ ok: boolean; text: string } | null>(null);

  // Шаг 2
  const [dragActive, setDragActive] = useState(false);
  const [uploadedFileMeta, setUploadedFileMeta] = useState<{ name: string; sizeKb: number } | null>(null);
  const [manualEditOpen, setManualEditOpen] = useState(false);
  const [wishes, setWishes] = useState(formState.custom_instructions || "");
  const [aiTask, setAiTask] = useState<AiTaskSnapshot | null>(null);
  const [parsedProfile, setParsedProfile] = useState<GuiFormState>(formState);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // Шаг 3
  const [searchStarted, setSearchStarted] = useState(false);
  const [searchRunning, setSearchRunning] = useState(false);
  const [searchLogTail, setSearchLogTail] = useState("");

  const pollTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current) window.clearInterval(pollTimerRef.current);
    };
  }, []);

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
        language: "ru",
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
            if (resultState) setParsedProfile(resultState);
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
    try {
      await api.saveState(
        { ...parsedProfile, custom_instructions: wishes || parsedProfile.custom_instructions },
        parsedProfile.profile_id,
      );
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
        className="h-16 px-8 border-b flex items-center justify-between shrink-0"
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
      <div className="flex-1 flex items-center justify-center px-6 py-5">
        <div
          className="w-full max-w-[820px] rounded-2xl border p-7 space-y-5"
          style={{
            backgroundColor: "var(--bg-surface)",
            borderColor: "var(--border-hairline)",
            boxShadow: "var(--shadow-studio)",
          }}
        >
          <h1 className="text-[24px] font-bold tracking-[-0.02em]" style={{ color: "var(--text-primary)" }}>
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
                { num: 1 as const, label: "Шаг 1. Подключить бесплатный ИИ" },
                { num: 2 as const, label: "Шаг 2. Загрузить резюме" },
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
                  {idx < 2 && <div className="hidden md:block flex-1 h-px max-w-[40px]" style={{ backgroundColor: "var(--border-hairline)" }} />}
                </React.Fragment>
              );
            })}
          </div>

          {/* Шаг 1 */}
          {step === 1 && (
            <div className="space-y-4">
              <div>
                <h2 className="text-[19px] font-bold" style={{ color: "var(--text-primary)" }}>
                  Подключите бесплатный ключ Google Gemini
                </h2>
                <p className="text-[13.5px] mt-1" style={{ color: "var(--text-secondary)" }}>
                  Он нужен для оценки вакансий, проверки компаний и написания честных откликов.
                </p>
              </div>

              <div
                className="rounded-xl border p-4 space-y-2.5"
                style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[13.5px] font-semibold inline-flex items-center gap-1.5" style={{ color: "var(--text-primary)" }}>
                    <KeyRound size={15} strokeWidth={1.85} style={{ color: "var(--accent-primary)" }} />
                    <span>Как получить ключ за 1 минуту</span>
                  </span>
                  <a
                    href="https://aistudio.google.com/apikey"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-[12.5px] font-semibold inline-flex items-center gap-1 hover:underline"
                    style={{ color: "var(--accent-soft-text)" }}
                  >
                    <span>Открыть AI Studio</span>
                    <ExternalLink size={12.5} strokeWidth={2} />
                  </a>
                </div>
                <ol className="text-[13px] space-y-1 list-decimal list-inside" style={{ color: "var(--text-secondary)" }}>
                  <li>Войдите в Google AI Studio под обычным Google-аккаунтом.</li>
                  <li>Нажмите Create API key и скопируйте созданную строку ключа.</li>
                  <li>Вставьте ключ ниже и нажмите «Проверить ключ».</li>
                </ol>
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

              <div className="flex justify-center pt-2">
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

          {/* Шаг 2: 2 колонки строго по otklik_ui_08 */}
          {step === 2 && (
            <div className="space-y-5">
              <div>
                <h2 className="text-[20px] font-bold" style={{ color: "var(--text-primary)" }}>
                  Загрузите ваше резюме, остальное настроим сами
                </h2>
                <p className="text-[13.5px] mt-1" style={{ color: "var(--text-secondary)" }}>
                  ИИ автоматически распознает ваш опыт и настроит профиль
                </p>
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-5 items-stretch">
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
                  className="rounded-2xl border-2 border-dashed p-6 flex flex-col items-center justify-center text-center cursor-pointer transition-colors space-y-2.5 min-h-[240px]"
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
                    <FileText size={44} strokeWidth={1.5} style={{ color: "var(--text-muted)" }} />
                    {(uploadedFileMeta || parsedProfile.bio?.trim()) && (
                      <span
                        className="w-5 h-5 rounded-full flex items-center justify-center absolute -bottom-1 -right-1 text-white"
                        style={{ backgroundColor: "var(--status-high-solid)" }}
                      >
                        <Check size={12} strokeWidth={2.8} />
                      </span>
                    )}
                  </div>

                  <div className="text-[14px] font-semibold" style={{ color: "var(--text-primary)" }}>
                    Перетащите файл PDF или Word (.docx) сюда
                  </div>

                  {aiTask && aiTask.status === "running" ? (
                    <div className="w-full max-w-[240px] space-y-1.5 pt-1">
                      <div className="text-[12.5px] font-medium flex items-center justify-center gap-1.5" style={{ color: "var(--accent-soft-text)" }}>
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
                    <div className="space-y-1">
                      <div className="text-[13px] font-semibold inline-flex items-center gap-1" style={{ color: "var(--status-high)" }}>
                        <span>{uploadedFileMeta.name} загружен</span>
                        <Check size={13} strokeWidth={2.4} />
                      </div>
                      <div className="text-[12px]" style={{ color: "var(--text-muted)" }}>
                        {uploadedFileMeta.name.split(".").pop()?.toUpperCase()} · {uploadedFileMeta.sizeKb} КБ
                      </div>
                      <div className="pt-1 text-[13px] font-medium" style={{ color: "var(--accent-soft-text)" }}>
                        Заменить файл
                      </div>
                    </div>
                  ) : parsedProfile.bio?.trim() ? (
                    <div className="space-y-1">
                      <div className="text-[13px] font-semibold inline-flex items-center gap-1" style={{ color: "var(--status-high)" }}>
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
                  className="rounded-2xl border p-5 flex flex-col justify-between space-y-4"
                  style={{
                    backgroundColor: "var(--bg-surface)",
                    borderColor: "var(--border-hairline)",
                  }}
                >
                  <div className="space-y-3.5">
                    <h3 className="text-[14.5px] font-bold" style={{ color: "var(--text-primary)" }}>
                      Вот кого мы будем искать для вас:
                    </h3>

                    {!manualEditOpen ? (
                      <div className="space-y-2.5 text-[13px]">
                        <div className="grid grid-cols-[120px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Роль:</span>
                          <span
                            className="px-3 py-1 rounded-lg border text-[12.5px] font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {parsedProfile.profile_name || "Укажем после загрузки"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[120px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Формат:</span>
                          <span
                            className="px-3 py-1 rounded-lg border text-[12.5px] font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {parsedProfile.remote_only ? "Удалённо из дома" : "Удалёнка, гибрид или офис"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[120px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Ключевые навыки:</span>
                          <span
                            className="px-3 py-1 rounded-lg border text-[12.5px] font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                            title={previewSkills.join(", ")}
                          >
                            {previewSkills.length > 0 ? previewSkills.join(", ") : "Определятся из резюме"}
                          </span>
                        </div>

                        <div className="grid grid-cols-[120px_1fr] items-center gap-2">
                          <span style={{ color: "var(--text-secondary)" }}>Контакты для писем:</span>
                          <span
                            className="px-3 py-1 rounded-lg border text-[12.5px] font-medium truncate"
                            style={{ backgroundColor: "var(--bg-studio)", borderColor: "var(--border-studio)" }}
                          >
                            {contactsSummary ? `${contactsSummary} подтянуты` : "Можно добавить вручную"}
                          </span>
                        </div>
                      </div>
                    ) : (
                      <div className="space-y-2.5 text-[12.5px]">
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
                      className="text-[13px] font-medium hover:underline"
                      style={{ color: "var(--accent-soft-text)" }}
                    >
                      {manualEditOpen ? "Готово" : "Изменить вручную"}
                    </button>
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-center gap-3 pt-2">
                <button
                  type="button"
                  onClick={() => setStep(1)}
                  className="btn-outline h-11 px-4 rounded-xl text-[13.5px] font-medium inline-flex items-center gap-1.5"
                >
                  <ArrowLeft size={15} strokeWidth={1.85} />
                  <span>Назад</span>
                </button>
                <button
                  type="button"
                  onClick={() => void handleConfirmStep2AndSearch()}
                  className="btn-primary h-11 px-7 rounded-xl text-[14px] font-semibold inline-flex items-center gap-2"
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
    </div>
  );
};
