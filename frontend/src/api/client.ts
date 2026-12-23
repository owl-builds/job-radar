import type {
  AiTaskSnapshot,
  AppStateResponse,
  ClipperInstallInfoResponse,
  ClipperInstallLaunchResponse,
  ClipperOpenFolderResponse,
  ClipperPingResponse,
  CompanyBlacklistV4Response,
  DeepAudit,
  GuiFormState,
  HrReplySuggestPayload,
  HrReplySuggestResponse,
  InterviewPrepResponse,
  KeysBundleExportResponse,
  KeysBundleImportResponse,
  KeysBundlePreviewResponse,
  LearningRule,
  LetterExample,
  LogsResponse,
  ManualImportVacancyRequest,
  ManualImportVacancyResponse,
  MarketInsightsResponse,
  MarketPresetRequest,
  MarketPresetResponse,
  ProfileSummary,
  RestoreVacancyResponse,
  ResumeRecommendationsResponse,
  ResumeStudioApplyProfileResponse,
  ResumeStudioAssembleResponse,
  ResumeStudioAuditResponse,
  ResumeStudioBuildFromScratchRequest,
  ResumeStudioBuildFromScratchResponse,
  ResumeStudioExportDocxResponse,
  SchedulerInfo,
  SimulatorEvaluatePayload,
  SimulatorEvaluateResponse,
  SimulatorQuestionPayload,
  SimulatorQuestionResponse,
  SimulatorTranscribePayload,
  SimulatorTranscribeResponse,
  SourceRejectionsResponse,
  TgPollerStatus,
  UpdateApplyResponse,
  UpdateDismissResponse,
  UpdateStatusResponse,
  UserVacancyStatus,
  VacanciesResponse,
  VacancyDuplicatesResponse,
  VacancyItem,
} from "./types";
import {
  normalizeDuplicateSiblings,
  normalizeMarketInsights,
  normalizeResumeRecommendations,
  parseInterviewPrep,
} from "../utils/v4";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });
  const text = await resp.text();
  let data: Record<string, unknown> = {};
  if (text) {
    try {
      data = JSON.parse(text) as Record<string, unknown>;
    } catch {
      throw new Error(`Некорректный ответ сервера (HTTP ${resp.status})`);
    }
  }
  if (!resp.ok) {
    const msg = String(data.error || data.message || `Ошибка запроса (HTTP ${resp.status})`);
    throw new Error(msg);
  }
  return data as T;
}

function postJson<T>(url: string, body: Record<string, unknown> = {}): Promise<T> {
  return requestJson<T>(url, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export const api = {
  getState(profileId?: string): Promise<AppStateResponse> {
    const qs = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : "";
    return requestJson<AppStateResponse>(`/api/state${qs}`);
  },

  saveState(
    state: GuiFormState,
    previousProfileId?: string,
  ): Promise<{
    ok: boolean;
    profile_id: string;
    profile_file: string;
    profiles: ProfileSummary[];
  }> {
    return postJson("/api/save", {
      ...state,
      previous_profile_id: previousProfileId ?? state.profile_id,
    });
  },

  switchProfile(profileId: string): Promise<{
    ok: boolean;
    state: GuiFormState;
    learning_rules: LearningRule[];
    letter_examples: LetterExample[];
    unreflected_feedback_count: number;
    auto_reflection_threshold: number;
    profiles: ProfileSummary[];
    source_health: AppStateResponse["source_health"];
  }> {
    return postJson("/api/profiles/switch", { profile_id: profileId });
  },

  createProfile(name: string): Promise<{
    ok: boolean;
    state: GuiFormState;
    profiles: ProfileSummary[];
  }> {
    return postJson("/api/profiles/create", { name });
  },

  toggleProfile(profileId: string, enabled: boolean): Promise<{ ok: boolean; profiles: ProfileSummary[] }> {
    return postJson("/api/profiles/toggle", { profile_id: profileId, enabled });
  },

  deleteProfile(profileId: string): Promise<{
    ok: boolean;
    state: GuiFormState;
    profiles: ProfileSummary[];
  }> {
    return postJson("/api/profiles/delete", { profile_id: profileId });
  },

  getVacancies(params: {
    user_status?: string;
    min_score?: number | "matching";
    source?: string;
    q?: string;
    audit_verdict?: string;
    sort?: "urgent" | "score" | "newest";
    profile_id?: string;
    limit?: number;
  }): Promise<VacanciesResponse> {
    const sp = new URLSearchParams();
    if (params.user_status) sp.set("user_status", params.user_status);
    if (params.min_score !== undefined) sp.set("min_score", String(params.min_score));
    if (params.source) sp.set("source", params.source);
    if (params.q) sp.set("q", params.q);
    if (params.audit_verdict) sp.set("audit_verdict", params.audit_verdict);
    if (params.sort) sp.set("sort", params.sort);
    if (params.profile_id) sp.set("profile_id", params.profile_id);
    if (params.limit) sp.set("limit", String(params.limit));
    return requestJson<VacanciesResponse>(`/api/vacancies?${sp.toString()}`);
  },

  updateFeedback(payload: {
    id: number;
    url?: string;
    user_status: UserVacancyStatus;
    feedback_reason?: string;
    learning_rule_text?: string;
    learning_rule_scope?: string;
    save_learning_rule?: boolean;
  }): Promise<{
    ok: boolean;
    vacancy: VacancyItem;
    learning_rule?: LearningRule | null;
    unreflected_feedback_count: number;
    auto_reflection_threshold: number;
    auto_reflection_triggered?: boolean;
    counts: Record<string, number>;
    new_matching_count: number;
  }> {
    return postJson("/api/vacancies/feedback", payload as Record<string, unknown>);
  },

  saveLetter(payload: {
    id: number;
    url?: string;
    cover_letter: string;
    allow_empty?: boolean;
    silent?: boolean;
  }): Promise<{ ok: boolean; vacancy: VacancyItem }> {
    return postJson("/api/vacancies/apply-letter", payload as Record<string, unknown>);
  },

  generateLetter(payload: {
    id: number;
    url?: string;
    regenerate?: boolean;
    style_hint?: string;
  }): Promise<{
    ok: boolean;
    cover_letter: string;
    cover_letter_model: string;
    letter_warnings: string[];
    vacancy: VacancyItem;
  }> {
    return postJson("/api/vacancies/generate-letter", payload as Record<string, unknown>);
  },

  deepCheck(payload: { id: number; url?: string }): Promise<{
    ok: boolean;
    audit: DeepAudit;
    vacancy: VacancyItem;
  }> {
    return postJson("/api/vacancies/audit", payload as Record<string, unknown>);
  },

  generateFollowup(payload: { id: number; url?: string }): Promise<{
    ok: boolean;
    followup_text: string;
    llm_model: string;
    warnings: string[];
  }> {
    return postJson("/api/vacancies/generate-followup", payload as Record<string, unknown>);
  },

  learnFromLetter(payload: {
    id: number;
    url?: string;
    golden_letter: string;
  }): Promise<{
    ok: boolean;
    saved_example_id: number;
    learned_summary: string;
    rules_added: LearningRule[];
    rules_updated: LearningRule[];
    rules: LearningRule[];
    letter_examples: LetterExample[];
    vacancy: VacancyItem;
  }> {
    return postJson("/api/vacancies/learn-from-letter", payload as Record<string, unknown>);
  },

  blacklistCompany(payload: {
    profile_id?: string;
    company?: string;
    id?: number;
    url?: string;
  }): Promise<{
    ok: boolean;
    company: string;
    company_blacklist: string[];
    skipped_count: number;
    counts: Record<string, number>;
    new_matching_count: number;
  }> {
    return postJson("/api/companies/blacklist", payload as Record<string, unknown>);
  },

  unblacklistCompany(payload: {
    profile_id?: string;
    company: string;
  }): Promise<{
    ok: boolean;
    company: string;
    company_blacklist: string[];
  }> {
    return postJson("/api/companies/unblacklist", payload as Record<string, unknown>);
  },

  getLearningRules(profileId?: string): Promise<{
    ok: boolean;
    rules: LearningRule[];
    letter_examples: LetterExample[];
    unreflected_feedback_count: number;
    auto_reflection_threshold: number;
  }> {
    const qs = profileId ? `?profile_id=${encodeURIComponent(profileId)}` : "";
    return requestJson(`/api/learning-rules${qs}`);
  },

  addLearningRule(payload: {
    profile_id?: string;
    rule_text: string;
    scope?: string;
    source_vacancy_id?: number;
  }): Promise<{ ok: boolean; rule: LearningRule; rules: LearningRule[] }> {
    return postJson("/api/learning-rules", payload as Record<string, unknown>);
  },

  updateLearningRule(payload: {
    id: number;
    enabled?: boolean;
    rule_text?: string;
    scope?: string;
  }): Promise<{ ok: boolean; rule: LearningRule; rules: LearningRule[] }> {
    return postJson("/api/learning-rules/update", payload as Record<string, unknown>);
  },

  deleteLearningRule(id: number, profileId?: string): Promise<{ ok: boolean; rules: LearningRule[] }> {
    return postJson("/api/learning-rules/delete", { id, profile_id: profileId });
  },

  reflectDecisions(profileId?: string): Promise<{
    ok?: boolean;
    summary?: string;
    rules_added?: LearningRule[];
    rules_updated?: LearningRule[];
    rules: LearningRule[];
    unreflected_feedback_count: number;
    auto_reflection_threshold: number;
  }> {
    return postJson("/api/learning-rules/reflect", { profile_id: profileId });
  },

  ingestCritique(payload: {
    critique_text: string;
    profile_id?: string;
    vacancy_id?: number;
    scope?: string;
  }): Promise<{
    ok: boolean;
    summary: string;
    rules_added: LearningRule[];
    rules_updated: LearningRule[];
    rules: LearningRule[];
  }> {
    return postJson("/api/learning-rules/ingest-critique", payload as Record<string, unknown>);
  },

  deleteLetterExample(id: number, profileId?: string): Promise<{ ok: boolean; letter_examples: LetterExample[] }> {
    return postJson("/api/letter-examples/delete", { id, profile_id: profileId });
  },

  startRescoreBorderline(payload: {
    profile_id?: string;
    min_border?: number;
    max_border?: number;
  }): Promise<{ ok: boolean; task_id: string }> {
    return postJson("/api/vacancies/rescore-borderline", { ...payload, async: true });
  },

  getRescoreStatus(taskId: string): Promise<AiTaskSnapshot> {
    return requestJson(`/api/rescore-borderline/status?task_id=${encodeURIComponent(taskId)}`);
  },

  startAiSetup(payload: Record<string, unknown>): Promise<{ task_id: string }> {
    return postJson("/api/ai-setup/start", payload);
  },

  getAiSetupStatus(taskId: string): Promise<AiTaskSnapshot> {
    return requestJson(`/api/ai-setup/status?task_id=${encodeURIComponent(taskId)}`);
  },

  startTgChannelsDiscovery(payload: {
    mode?: "match" | "expand";
    verify?: boolean;
    form?: Partial<GuiFormState>;
  }): Promise<{ task_id: string }> {
    return postJson("/api/tg-channels/start", payload as Record<string, unknown>);
  },

  getTgChannelsStatus(taskId: string): Promise<AiTaskSnapshot> {
    return requestJson(`/api/tg-channels/status?task_id=${encodeURIComponent(taskId)}`);
  },

  testLlm(payload: {
    provider: string;
    model?: string;
    api_key?: string;
    api_key_env?: string;
    base_url?: string;
  }): Promise<{
    ok: boolean;
    model?: string;
    latency_ms?: number;
    error?: string;
    auto_switched_model?: string;
  }> {
    return postJson("/api/test-llm", payload as Record<string, unknown>);
  },

  fetchLlmModels(payload: {
    provider: string;
    api_key?: string;
    api_key_env?: string;
    base_url?: string;
  }): Promise<{ ok: boolean; models: string[]; fallback_models?: string[]; error?: string }> {
    return postJson("/api/llm-models", payload as Record<string, unknown>);
  },

  detectTelegramChat(token: string): Promise<{
    chat_id: string;
    username?: string;
    bot_url?: string;
    test_sent?: boolean;
    message: string;
  }> {
    return postJson("/api/detect-chat", { token });
  },

  sendTelegramTest(payload: { token?: string; chat_id?: string }): Promise<{ ok: boolean; message: string }> {
    return postJson("/api/telegram/test", payload as Record<string, unknown>);
  },

  runPipeline(payload: {
    profile_id?: string;
    run_all_active?: boolean;
    dry_run?: boolean;
    limit?: number;
  }): Promise<{ message: string }> {
    return postJson("/api/run", payload as Record<string, unknown>);
  },

  getLogs(): Promise<LogsResponse> {
    return requestJson<LogsResponse>("/api/logs");
  },

  getTgPollerStatus(): Promise<TgPollerStatus> {
    return requestJson<TgPollerStatus>("/api/tg-poller/status");
  },

  toggleTgPoller(action: "start" | "stop"): Promise<TgPollerStatus> {
    return postJson("/api/tg-poller/toggle", { action });
  },

  setTgPollerAutostart(enabled: boolean): Promise<TgPollerStatus> {
    return postJson("/api/tg-poller/autostart", { enabled });
  },

  getSchedulerStatus(): Promise<SchedulerInfo & { ok?: boolean }> {
    return requestJson("/api/scheduler/status");
  },

  toggleScheduler(action: "enable" | "disable", intervalHours = 3): Promise<SchedulerInfo & { ok: boolean; message?: string }> {
    return postJson("/api/scheduler/toggle", { action, interval_hours: intervalHours });
  },

  openOutput(): Promise<{ ok: boolean; path?: string }> {
    return postJson("/api/open-output", {});
  },

  shutdown(): Promise<{ ok: boolean }> {
    return postJson("/api/shutdown", {});
  },

  /* ==================== МЕТОДЫ API v4.0 ==================== */

  async getMarketInsights(profileId?: string, force = false): Promise<MarketInsightsResponse> {
    const sp = new URLSearchParams();
    if (profileId) sp.set("profile_id", profileId);
    if (force) sp.set("force", "1");
    const qs = sp.toString() ? `?${sp.toString()}` : "";
    const raw = await requestJson<Record<string, unknown>>(`/api/v4/market-insights${qs}`);
    return normalizeMarketInsights(raw);
  },

  async getResumeRecommendations(payload: {
    profile_id?: string;
    force?: boolean;
  } = {}): Promise<ResumeRecommendationsResponse> {
    const raw = await postJson<Record<string, unknown>>(
      "/api/v4/resume-recommendations",
      payload as Record<string, unknown>,
    );
    return normalizeResumeRecommendations(raw);
  },

  async generateInterviewPrep(payload: {
    vacancy_id: number;
    profile_id?: string;
    force?: boolean;
    regenerate?: boolean;
  }): Promise<InterviewPrepResponse> {
    const raw = await postJson<Record<string, unknown>>("/api/v4/interview-prep", {
      vacancy_id: payload.vacancy_id,
      ...(payload.profile_id ? { profile_id: payload.profile_id } : {}),
      ...(payload.force ? { force: true } : {}),
      ...(payload.regenerate ? { regenerate: true } : {}),
    });
    const parsed = parseInterviewPrep(raw);
    if (!parsed) {
      throw new Error("Сервер вернул пустой разбор к собеседованию");
    }
    return {
      ok: raw.ok !== false,
      vacancy_id: typeof raw.vacancy_id === "number" ? raw.vacancy_id : payload.vacancy_id,
      prep: parsed,
      vacancy: (raw.vacancy as VacancyItem | undefined) ?? undefined,
      llm_model: typeof raw.llm_model === "string" ? raw.llm_model : parsed.llm_model,
    };
  },

  async getVacancyDuplicates(vacancyId: number, profileId?: string): Promise<VacancyDuplicatesResponse> {
    const sp = new URLSearchParams({ vacancy_id: String(vacancyId) });
    if (profileId) sp.set("profile_id", profileId);
    const raw = await requestJson<Record<string, unknown>>(`/api/v4/duplicates?${sp.toString()}`);
    const siblings = normalizeDuplicateSiblings(
      raw.duplicate_siblings ?? raw.siblings ?? raw.items ?? [],
    );
    const count =
      typeof raw.duplicate_count === "number"
        ? raw.duplicate_count
        : siblings.length > 0
          ? siblings.length + 1
          : 0;
    return {
      ok: raw.ok !== false,
      vacancy_id: typeof raw.vacancy_id === "number" ? raw.vacancy_id : vacancyId,
      duplicate_group_id:
        typeof raw.duplicate_group_id === "string" ? raw.duplicate_group_id : null,
      duplicate_count: count,
      duplicate_siblings: siblings,
    };
  },

  /* ==================== МЕТОДЫ API v4.1 (ЭКСПОРТ / ИМПОРТ КЛЮЧЕЙ) ==================== */

  exportKeysBundle(payload: {
    passphrase: string;
    include_llm_keys: boolean;
    include_telegram: boolean;
    include_app_settings: boolean;
  }): Promise<KeysBundleExportResponse> {
    return postJson("/api/v4/keys-bundle/export", payload as Record<string, unknown>);
  },

  previewKeysBundle(payload: {
    content: string;
    passphrase: string;
  }): Promise<KeysBundlePreviewResponse> {
    return postJson("/api/v4/keys-bundle/preview", payload as Record<string, unknown>);
  },

  importKeysBundle(payload: {
    content: string;
    passphrase: string;
    apply_llm_keys: boolean;
    apply_telegram: boolean;
    apply_app_settings: boolean;
  }): Promise<KeysBundleImportResponse> {
    return postJson("/api/v4/keys-bundle/import", payload as Record<string, unknown>);
  },

  /* ==================== МЕТОДЫ API v4.2 ==================== */

  getSourceRejections(params: {
    source?: string;
    limit?: number;
    profile_id?: string;
  } = {}): Promise<SourceRejectionsResponse> {
    const sp = new URLSearchParams();
    if (params.source) sp.set("source", params.source);
    sp.set("limit", String(params.limit ?? 80));
    if (params.profile_id) sp.set("profile_id", params.profile_id);
    return requestJson<SourceRejectionsResponse>(`/api/v4/sources/rejections?${sp.toString()}`);
  },

  restoreVacancy(id: number): Promise<RestoreVacancyResponse> {
    return postJson<RestoreVacancyResponse>(`/api/v4/vacancies/${encodeURIComponent(String(id))}/restore`, {});
  },

  async updateCompanyBlacklistV4(payload: {
    action: "add" | "remove";
    company: string;
    profile_id?: string;
    id?: number;
    url?: string;
  }): Promise<CompanyBlacklistV4Response> {
    try {
      return await postJson<CompanyBlacklistV4Response>("/api/v4/company-blacklist", {
        action: payload.action,
        company: payload.company,
        ...(payload.profile_id ? { profile_id: payload.profile_id } : {}),
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "";
      if (/404|Not Found/i.test(msg)) {
        if (payload.action === "add") {
          const fallback = await postJson<{ ok: boolean; company_blacklist: string[] }>(
            "/api/companies/blacklist",
            {
              profile_id: payload.profile_id,
              company: payload.company,
              id: payload.id,
              url: payload.url,
            },
          );
          return { ok: fallback.ok, company_blacklist: fallback.company_blacklist || [] };
        }
        const fallback = await postJson<{ ok: boolean; company_blacklist: string[] }>(
          "/api/companies/unblacklist",
          {
            profile_id: payload.profile_id,
            company: payload.company,
          },
        );
        return { ok: fallback.ok, company_blacklist: fallback.company_blacklist || [] };
      }
      throw err;
    }
  },

  manualImportVacancy(payload: ManualImportVacancyRequest): Promise<ManualImportVacancyResponse> {
    return postJson<ManualImportVacancyResponse>(
      "/api/v4/vacancies/manual-import",
      payload as unknown as Record<string, unknown>,
    );
  },

  applyMarketPreset(payload: MarketPresetRequest): Promise<MarketPresetResponse> {
    return postJson<MarketPresetResponse>(
      "/api/v4/market-preset",
      payload as unknown as Record<string, unknown>,
    );
  },

  auditResumeStudio(payload: {
    vacancy_id?: number;
    profile_id?: string;
  } = {}): Promise<ResumeStudioAuditResponse> {
    return postJson<ResumeStudioAuditResponse>(
      "/api/v4/resume-studio/audit",
      payload as Record<string, unknown>,
    );
  },

  assembleResumeStudio(payload: {
    base_resume_text: string;
    accepted_edits: { id: string; before: string; after: string; section: string }[];
  }): Promise<ResumeStudioAssembleResponse> {
    return postJson<ResumeStudioAssembleResponse>(
      "/api/v4/resume-studio/assemble",
      payload as unknown as Record<string, unknown>,
    );
  },

  exportResumeDocx(payload: {
    resume_text: string;
    full_name?: string;
    target_role?: string;
  }): Promise<ResumeStudioExportDocxResponse> {
    return postJson<ResumeStudioExportDocxResponse>(
      "/api/v4/resume-studio/export-docx",
      payload as unknown as Record<string, unknown>,
    );
  },

  buildResumeFromScratch(
    payload: ResumeStudioBuildFromScratchRequest,
  ): Promise<ResumeStudioBuildFromScratchResponse> {
    return postJson<ResumeStudioBuildFromScratchResponse>(
      "/api/v4/resume-studio/build-from-scratch",
      payload as unknown as Record<string, unknown>,
    );
  },

  applyResumeToProfile(payload: {
    resume_text: string;
    profile_id?: string;
  }): Promise<ResumeStudioApplyProfileResponse> {
    return postJson<ResumeStudioApplyProfileResponse>(
      "/api/v4/resume-studio/apply-profile",
      payload as Record<string, unknown>,
    );
  },

  /* ==================== МЕТОДЫ API v4.3 (АВТООБНОВЛЕНИЕ) ==================== */

  getUpdateStatus(force = false): Promise<UpdateStatusResponse> {
    const flag = force ? "1" : "0";
    return requestJson<UpdateStatusResponse>(`/api/v4/updates/status?force=${flag}`);
  },

  dismissUpdate(version: string): Promise<UpdateDismissResponse> {
    return postJson<UpdateDismissResponse>("/api/v4/updates/dismiss", { version });
  },

  applyUpdate(): Promise<UpdateApplyResponse> {
    return postJson<UpdateApplyResponse>("/api/v4/updates/apply", {});
  },

  /* ==================== МЕТОДЫ API v4.3 (КЛИППЕР И СИМУЛЯТОР СОБЕСЕДОВАНИЙ) ==================== */

  getClipperPing(): Promise<ClipperPingResponse> {
    return requestJson<ClipperPingResponse>("/api/v4/clipper/ping");
  },

  getClipperInstallInfo(): Promise<ClipperInstallInfoResponse> {
    return requestJson<ClipperInstallInfoResponse>("/api/v4/clipper/install-info");
  },

  launchClipperInstall(payload: {
    browser_id: string;
    open_folder?: boolean;
  }): Promise<ClipperInstallLaunchResponse> {
    return postJson<ClipperInstallLaunchResponse>(
      "/api/v4/clipper/install-launch",
      payload as unknown as Record<string, unknown>,
    );
  },

  openClipperFolder(): Promise<ClipperOpenFolderResponse> {
    return postJson<ClipperOpenFolderResponse>("/api/v4/clipper/open-folder", {});
  },

  requestInterviewSimQuestion(payload: SimulatorQuestionPayload): Promise<SimulatorQuestionResponse> {
    return postJson<SimulatorQuestionResponse>(
      "/api/v4/interview-sim/question",
      payload as unknown as Record<string, unknown>,
    );
  },

  evaluateInterviewSimAnswer(payload: SimulatorEvaluatePayload): Promise<SimulatorEvaluateResponse> {
    return postJson<SimulatorEvaluateResponse>(
      "/api/v4/interview-sim/evaluate",
      payload as unknown as Record<string, unknown>,
    );
  },

  transcribeInterviewAudio(payload: SimulatorTranscribePayload): Promise<SimulatorTranscribeResponse> {
    return postJson<SimulatorTranscribeResponse>(
      "/api/v4/interview-sim/transcribe",
      payload as unknown as Record<string, unknown>,
    );
  },

  suggestHrReplies(payload: HrReplySuggestPayload): Promise<HrReplySuggestResponse> {
    return postJson<HrReplySuggestResponse>(
      "/api/v4/hr-reply/suggest",
      payload as unknown as Record<string, unknown>,
    );
  },
};
