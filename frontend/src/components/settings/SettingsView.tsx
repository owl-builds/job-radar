import React, { useCallback, useEffect, useRef, useState } from "react";
import { AlertCircle, Check, Cloud, Loader2, Plus, Puzzle, RefreshCw, Sparkles, Trash2, X } from "lucide-react";
import type {
  AppStateResponse,
  GuiFormState,
  LearningRule,
  LetterExample,
  ProfileSummary,
} from "../../api/types";
import { ResumeProfileTab } from "./ResumeProfileTab";
import { AiMemoryTab } from "./AiMemoryTab";
import { AutopilotTab } from "./AutopilotTab";
import { KeysTelegramTab } from "./KeysTelegramTab";

export type SettingsTabId = "profile" | "memory" | "autopilot" | "keys";
type AutoSaveStatus = "idle" | "saving" | "saved" | "error";

interface SettingsViewProps {
  initialTab?: SettingsTabId;
  appState: AppStateResponse;
  form: GuiFormState;
  borderlineCount: number;
  lastCheckAt?: string;
  onChangeForm: (next: GuiFormState) => void;
  onSaveForm: (next?: GuiFormState, opts?: { silent?: boolean }) => Promise<boolean>;
  saving: boolean;
  onSwitchProfile: (profileId: string) => Promise<void>;
  onCreateProfile: (name: string) => Promise<void>;
  onDeleteProfile: (profileId: string) => Promise<void>;
  onToggleProfile: (profileId: string, enabled: boolean) => Promise<void>;
  onOpenOnboarding: () => void;
  onOpenResumeRecommendations: () => void;
  onOpenResumeFromScratch: () => void;
  onRulesChanged: (rules: LearningRule[]) => void;
  onExamplesChanged: (examples: LetterExample[]) => void;
  onBlacklistChanged: (bl: string[]) => void;
  onReflectionCountChanged: (count: number) => void;
  onReloadAll: () => Promise<void>;
  onRunPipeline: () => Promise<void>;
  isPipelineRunning: boolean;
  onNotify: (message: string, tone?: "info" | "success" | "error") => void;
  profiles: ProfileSummary[];
  onCheckUpdates?: () => void;
  checkingUpdates?: boolean;
}

export const SettingsView: React.FC<SettingsViewProps> = ({
  initialTab = "profile",
  appState,
  form,
  borderlineCount,
  lastCheckAt,
  onChangeForm,
  onSaveForm,
  saving,
  onSwitchProfile,
  onCreateProfile,
  onDeleteProfile,
  onToggleProfile,
  onOpenOnboarding,
  onOpenResumeRecommendations,
  onOpenResumeFromScratch,
  onRulesChanged,
  onExamplesChanged,
  onBlacklistChanged,
  onReflectionCountChanged,
  onReloadAll,
  onRunPipeline,
  isPipelineRunning,
  onNotify,
  profiles,
  onCheckUpdates,
  checkingUpdates = false,
}) => {
  const [tab, setTab] = useState<SettingsTabId>(initialTab);
  const [creatingProfile, setCreatingProfile] = useState(false);
  const [newProfileName, setNewProfileName] = useState("");
  const [autoSaveStatus, setAutoSaveStatus] = useState<AutoSaveStatus>("idle");
  const [clipperGuideOpen, setClipperGuideOpen] = useState(false);

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const lastSavedJsonRef = useRef<string>(JSON.stringify(appState.state));
  const activeProfileIdRef = useRef<string>(appState.state.profile_id);
  const debounceTimerRef = useRef<number | null>(null);
  const savedBadgeTimerRef = useRef<number | null>(null);
  const saveSeqRef = useRef<number>(0);

  useEffect(() => {
    setTab(initialTab);
  }, [initialTab]);

  useEffect(() => {
    scrollContainerRef.current?.scrollTo({ top: 0 });
  }, [tab]);

  // Синхронизируем опорный снимок при загрузке/переключении профиля или внешнем сохранении
  useEffect(() => {
    const serverJson = JSON.stringify(appState.state);
    if (activeProfileIdRef.current !== appState.state.profile_id) {
      if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
      activeProfileIdRef.current = appState.state.profile_id;
      setAutoSaveStatus("idle");
    }
    lastSavedJsonRef.current = serverJson;
  }, [appState.state]);

  useEffect(() => {
    return () => {
      if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
      if (savedBadgeTimerRef.current) window.clearTimeout(savedBadgeTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!clipperGuideOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setClipperGuideOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [clipperGuideOpen]);

  const performSilentSave = useCallback(
    async (snapshot: GuiFormState) => {
      const snapJson = JSON.stringify(snapshot);
      if (snapJson === lastSavedJsonRef.current) return true;
      const seq = ++saveSeqRef.current;
      setAutoSaveStatus("saving");
      const ok = await onSaveForm(snapshot, { silent: true });
      if (seq !== saveSeqRef.current) return ok;
      if (ok) {
        lastSavedJsonRef.current = snapJson;
        setAutoSaveStatus("saved");
        if (savedBadgeTimerRef.current) window.clearTimeout(savedBadgeTimerRef.current);
        savedBadgeTimerRef.current = window.setTimeout(() => {
          setAutoSaveStatus("idle");
        }, 2000);
      } else {
        setAutoSaveStatus("error");
      }
      return ok;
    },
    [onSaveForm],
  );

  // Тихое автосохранение с debounce 500 мс при любом изменении формы
  useEffect(() => {
    if (form.profile_id !== appState.state.profile_id) return;
    const curJson = JSON.stringify(form);
    if (curJson === lastSavedJsonRef.current) return;

    if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
    debounceTimerRef.current = window.setTimeout(() => {
      void performSilentSave(form);
    }, 500);

    return () => {
      if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
    };
  }, [form, appState.state.profile_id, performSilentSave]);

  // Мгновенный коммит и сохранение (для кнопок «Готово» в модалках)
  const handleCommitImmediate = useCallback(
    async (nextForm: GuiFormState) => {
      if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
      onChangeForm(nextForm);
      await performSilentSave(nextForm);
    },
    [onChangeForm, performSilentSave],
  );

  // Адаптер для соседних вкладок, ожидающих Promise<void>
  const handleSaveVoid = useCallback(
    async (next?: GuiFormState) => {
      if (debounceTimerRef.current) window.clearTimeout(debounceTimerRef.current);
      const target = next || form;
      await performSilentSave(target);
    },
    [form, performSilentSave],
  );

  const tabs: { id: SettingsTabId; label: string }[] = [
    { id: "profile", label: "Мой профиль" },
    { id: "memory", label: "Предпочтения ИИ" },
    { id: "autopilot", label: "Автопилот и площадки" },
    { id: "keys", label: "Ключи и Telegram" },
  ];

  return (
    <div
      ref={scrollContainerRef}
      data-testid="settings-view"
      className="settings-scroll flex-1 min-w-0 h-full overflow-y-auto flex flex-col"
      style={{ backgroundColor: "var(--bg-settings-canvas)" }}
    >
      {/* Закреплённая чистая шапка раздела с автосохранением */}
      <header
        className="sticky top-0 z-20 px-8 pt-4 pb-0 border-b shrink-0"
        style={{ backgroundColor: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}
      >
        <div className="max-w-[920px] xl:max-w-[960px] mx-auto w-full">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-[24px] font-bold tracking-[-0.02em]" style={{ color: "var(--text-primary)" }}>
              Профиль и автопилот
            </h1>

            <div className="flex flex-wrap items-center gap-2">
              <div
                className="h-8.5 px-2.5 rounded-xl border inline-flex items-center gap-1.5 text-[13px]"
                style={{
                  backgroundColor: "var(--bg-surface)",
                  borderColor: "var(--border-hairline)",
                  boxShadow: "var(--shadow-card)",
                }}
              >
                <span style={{ color: "var(--text-muted)" }}>Активный профиль:</span>
                <select
                  data-testid="settings-profile-select"
                  value={form.profile_id}
                  onChange={(e) => void onSwitchProfile(e.target.value)}
                  className="bg-transparent font-semibold outline-none cursor-pointer max-w-[320px] truncate"
                  style={{ color: "var(--text-primary)" }}
                >
                  {profiles.map((p) => (
                    <option
                      key={p.id}
                      value={p.id}
                      style={{ backgroundColor: "var(--bg-surface)", color: "var(--text-primary)" }}
                    >
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>

              <button
                type="button"
                data-testid="btn-new-profile"
                onClick={() => setCreatingProfile((v) => !v)}
                className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1"
              >
                <Plus size={14} strokeWidth={2} />
                <span>Новый</span>
              </button>

              {profiles.length > 1 && (
                <button
                  type="button"
                  onClick={() => void onDeleteProfile(form.profile_id)}
                  className="btn-outline h-8.5 w-8.5 rounded-xl inline-flex items-center justify-center"
                  style={{ color: "var(--status-danger)" }}
                  title="Удалить текущий профиль"
                  aria-label="Удалить текущий профиль"
                >
                  <Trash2 size={14.5} strokeWidth={1.85} />
                </button>
              )}

              <button
                type="button"
                data-testid="btn-clipper-guide"
                onClick={() => setClipperGuideOpen(true)}
                className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                style={{ color: "var(--text-secondary)" }}
                title="Инструкция по установке расширения Отклик Клиппер"
              >
                <Puzzle size={13.5} strokeWidth={1.85} />
                <span>Клиппер</span>
              </button>

              <button
                type="button"
                onClick={onOpenOnboarding}
                className="btn-outline h-8.5 px-3 rounded-xl text-[13px] font-medium inline-flex items-center gap-1.5"
                style={{ color: "var(--text-secondary)" }}
                title="Открыть 3-шаговый мастер настройки"
              >
                <Sparkles size={13.5} strokeWidth={1.8} />
                <span>Мастер</span>
              </button>
            </div>
          </div>

          {creatingProfile && (
            <div
              className="mt-3 rounded-xl border p-2.5 flex items-center gap-2 max-w-[500px] ml-auto animate-fade-up"
              style={{
                backgroundColor: "var(--bg-studio)",
                borderColor: "var(--border-studio)",
              }}
            >
              <input
                value={newProfileName}
                onChange={(e) => setNewProfileName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && newProfileName.trim()) {
                    e.preventDefault();
                    void (async () => {
                      await onCreateProfile(newProfileName.trim());
                      setNewProfileName("");
                      setCreatingProfile(false);
                    })();
                  }
                }}
                placeholder="Название нового направления, например: Маркетолог или Аналитик"
                className="flex-1 h-8 px-3 rounded-lg border text-[13px] outline-none"
                style={{
                  backgroundColor: "var(--bg-letter)",
                  borderColor: "var(--border-hairline)",
                }}
              />
              <button
                type="button"
                disabled={!newProfileName.trim()}
                onClick={async () => {
                  const n = newProfileName.trim();
                  if (!n) return;
                  await onCreateProfile(n);
                  setNewProfileName("");
                  setCreatingProfile(false);
                }}
                className="btn-primary h-8 px-3.5 rounded-lg text-[12.5px] font-semibold"
              >
                Создать
              </button>
              <button
                type="button"
                onClick={() => setCreatingProfile(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Отменить создание"
              >
                <X size={14} strokeWidth={2} />
              </button>
            </div>
          )}

          {/* Полоса 4 чистых вкладок без цифр и БЕЗ overflow-x-auto + статус автосохранения справа */}
          <div className="flex items-end justify-between gap-4 mt-2.5 overflow-visible">
            <div className="flex items-center flex-wrap gap-7 overflow-visible">
              {tabs.map((item) => {
                const active = tab === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-settings-tab={item.id}
                    onClick={() => setTab(item.id)}
                    className="relative pb-2.5 pt-1 text-[14.5px] whitespace-nowrap transition-colors"
                    style={{
                      color: active ? "var(--accent-soft-text)" : "var(--text-secondary)",
                      fontWeight: active ? 600 : 500,
                    }}
                  >
                    <span>{item.label}</span>
                    {active && (
                      <span
                        className="absolute left-0 right-0 bottom-0 h-[2px] rounded-full"
                        style={{ backgroundColor: "var(--accent-primary)" }}
                      />
                    )}
                  </button>
                );
              })}
            </div>

            <div className="pb-2.5 shrink-0 inline-flex items-center gap-3.5 text-[13px] select-none">
              {onCheckUpdates && (
                <button
                  type="button"
                  data-testid="btn-check-updates"
                  disabled={checkingUpdates}
                  onClick={onCheckUpdates}
                  className="inline-flex items-center gap-1.5 font-medium transition-colors hover:underline disabled:opacity-60 whitespace-nowrap"
                  style={{ color: "var(--accent-soft-text)" }}
                  title="Проверить наличие новой версии на GitHub"
                >
                  <RefreshCw size={13} strokeWidth={2} className={checkingUpdates ? "animate-spin" : ""} />
                  <span>{checkingUpdates ? "Проверяем..." : "Проверить обновления"}</span>
                </button>
              )}

              <div
                data-testid="autosave-status"
                className="inline-flex items-center gap-1.5"
                style={{
                  color:
                    autoSaveStatus === "saved"
                      ? "var(--status-high)"
                      : autoSaveStatus === "error"
                        ? "var(--status-danger)"
                        : "var(--text-muted)",
                }}
              >
                {autoSaveStatus === "saving" ? (
                  <>
                    <Loader2 size={14} strokeWidth={2} className="animate-spin" />
                    <span>Сохраняем...</span>
                  </>
                ) : autoSaveStatus === "saved" ? (
                  <>
                    <Check size={14.5} strokeWidth={2.4} />
                    <span className="font-medium">Сохранено</span>
                  </>
                ) : autoSaveStatus === "error" ? (
                  <button
                    type="button"
                    onClick={() => void performSilentSave(form)}
                    className="inline-flex items-center gap-1.5 hover:underline font-medium"
                    style={{ color: "var(--status-danger)" }}
                  >
                    <AlertCircle size={14} strokeWidth={2} />
                    <span>Повторить сохранение</span>
                  </button>
                ) : (
                  <>
                    <Cloud size={14.5} strokeWidth={1.8} />
                    <span>Автосохранение включено</span>
                  </>
                )}
              </div>
            </div>
          </div>
        </div>
      </header>

      {/* Единая спокойная центрированная рабочая колонка (920px-960px) для всех 4 вкладок */}
      <main className="px-8 py-3.5 flex-1">
        <div className="max-w-[920px] xl:max-w-[960px] mx-auto w-full pb-2">
          {tab === "profile" && (
            <ResumeProfileTab
              form={form}
              onChangeForm={onChangeForm}
              onCommitImmediate={handleCommitImmediate}
              onToggleProfile={onToggleProfile}
              onReloadAll={onReloadAll}
              onOpenResumeRecommendations={onOpenResumeRecommendations}
              onOpenResumeFromScratch={onOpenResumeFromScratch}
              onBlacklistChanged={onBlacklistChanged}
              onNotify={onNotify}
            />
          )}

          {tab === "memory" && (
            <AiMemoryTab
              profileId={form.profile_id}
              minScore={form.min_score}
              borderlineCount={borderlineCount}
              rules={appState.learning_rules}
              examples={appState.letter_examples}
              blacklist={form.company_blacklist}
              unreflectedCount={appState.unreflected_feedback_count}
              reflectionThreshold={appState.auto_reflection_threshold}
              onRulesChanged={onRulesChanged}
              onExamplesChanged={onExamplesChanged}
              onBlacklistChanged={onBlacklistChanged}
              onReflectionCountChanged={onReflectionCountChanged}
              onNotify={onNotify}
            />
          )}

          {tab === "autopilot" && (
            <AutopilotTab
              form={form}
              sourceHealth={appState.source_health}
              lastCheckAt={lastCheckAt}
              saving={saving}
              isPipelineRunning={isPipelineRunning}
              onChangeForm={onChangeForm}
              onSaveForm={handleSaveVoid}
              onRunPipeline={onRunPipeline}
              onVacancyRestored={onReloadAll}
              onNotify={onNotify}
            />
          )}

          {tab === "keys" && (
            <KeysTelegramTab
              form={form}
              llmCatalog={appState.llm_catalog}
              deadProviders={appState.dead_providers}
              saving={saving}
              onChangeForm={onChangeForm}
              onSaveForm={handleSaveVoid}
              onReloadAll={onReloadAll}
              onNotify={onNotify}
            />
          )}
        </div>
      </main>

      {clipperGuideOpen && (
        <div
          data-testid="modal-clipper-guide"
          className="fixed inset-0 z-50 flex items-center justify-center p-5 backdrop-blur-[2px] animate-fade-up"
          style={{ backgroundColor: "var(--backdrop)" }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setClipperGuideOpen(false);
          }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Установка расширения Отклик Клиппер"
            className="w-full max-w-[520px] rounded-2xl border flex flex-col overflow-hidden"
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
              <h3
                className="text-[16.5px] font-semibold flex items-center gap-2"
                style={{ color: "var(--text-primary)" }}
              >
                <Puzzle size={17} strokeWidth={1.9} style={{ color: "var(--accent-primary)" }} />
                <span>Браузерное расширение «Отклик Клиппер»</span>
              </h3>
              <button
                type="button"
                onClick={() => setClipperGuideOpen(false)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)]"
                style={{ color: "var(--text-muted)" }}
                aria-label="Закрыть инструкцию"
              >
                <X size={16} strokeWidth={2} />
              </button>
            </div>

            <div className="p-6 space-y-3.5 text-[13.5px] leading-relaxed" style={{ color: "var(--text-secondary)" }}>
              <p style={{ color: "var(--text-primary)" }}>
                Позволяет оценивать открытую вакансию на hh.ru, LinkedIn, Habr Career и других сайтах в один клик прямо из браузера.
              </p>

              <ol className="space-y-2.5 list-decimal pl-5">
                <li>
                  Откройте страницу расширений: <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>chrome://extensions</code> (для Edge: <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>edge://extensions</code>, для Яндекса: <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>browser://extensions</code>).
                </li>
                <li>
                  Включите переключатель <span className="font-semibold" style={{ color: "var(--text-primary)" }}>«Режим разработчика»</span> и нажмите <span className="font-semibold" style={{ color: "var(--text-primary)" }}>«Загрузить распакованное расширение»</span>.
                </li>
                <li>
                  Выберите папку <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>extension/</code> рядом с Откликом. Адрес по умолчанию: <code className="px-1.5 py-0.5 rounded font-mono text-[12px]" style={{ backgroundColor: "var(--bg-subtle)", color: "var(--text-primary)" }}>http://127.0.0.1:18765</code> (при занятости расширение само найдёт Отклик в пуле 18765-18769).
                </li>
              </ol>

              <div
                className="rounded-xl border px-3.5 py-2.5 text-[12.5px]"
                style={{
                  backgroundColor: "var(--accent-soft)",
                  borderColor: "var(--accent-soft-border)",
                  color: "var(--accent-soft-text)",
                }}
              >
                Расширение работает строго локально по клику и не отправляет данные на сторонние серверы.
              </div>
            </div>

            <div
              className="px-6 py-3.5 border-t flex justify-end"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-studio)",
              }}
            >
              <button
                type="button"
                onClick={() => setClipperGuideOpen(false)}
                className="btn-primary h-9 px-4 rounded-xl text-[13px] font-semibold"
              >
                Понятно
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
