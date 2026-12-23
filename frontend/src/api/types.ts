export type ThemeMode = "light" | "dark";

export type AppSection = "inbox" | "applications" | "insights" | "settings";

export type UserVacancyStatus =
  | "new"
  | "saved"
  | "applied"
  | "interview"
  | "offer"
  | "rejected"
  | "irrelevant";

export type AuditVerdict = "clean" | "suspicious" | "high_risk" | "";

export type LearningScope = "all" | "scoring" | "audit" | "letter";

export type GenderMode = "auto" | "female" | "male" | "neutral";
export type TargetMarket = "ru" | "cis" | "global_en";
export type TargetLanguage = "ru" | "en";
export type ProfessionDomain = "general" | "it" | "business_ved" | "creative";
export type SourceHealthCode = "matched" | "no_matches" | "empty_ok" | "error" | "disabled";

export interface LlmProviderCard {
  id: string;
  provider: string;
  model: string;
  api_key_env: string;
  api_key: string;
  base_url: string;
  enabled: boolean;
}

export interface LlmCatalogItem {
  label: string;
  provider_type: string;
  default_base_url: string;
  default_model: string;
  default_api_key_env: string;
  requires_key: boolean;
  models: string[];
  key_url?: string;
}

export interface SkillTiers {
  hands_on_experience: string[];
  ai_assisted_stack: string[];
  hard_no_claims: string[];
}

export interface CandidateFacts {
  roles: string[];
  skills: string[];
  tools: string[];
  projects: string[];
  achievements: string[];
}

export interface LearningRule {
  id: number;
  profile_id: string;
  scope: LearningScope | string;
  rule_text: string;
  source_vacancy_id?: number | null;
  enabled: boolean;
  origin?: string;
  created_at?: string;
  updated_at?: string;
}

export interface LetterExample {
  id: number;
  profile_id: string;
  vacancy_id?: number | null;
  vacancy_title: string;
  company: string;
  original_letter?: string;
  golden_letter: string;
  learned_note?: string;
  created_at?: string;
}

export interface ProfileSummary {
  id: string;
  name: string;
  enabled: boolean;
  email?: string;
  portfolio_url?: string;
  telegram_contact?: string;
  whatsapp_contact?: string;
  salary_expectation?: string;
  languages?: Record<string, string>;
  excluded_projects_for_letters?: string[];
  non_target_roles?: string[];
  honesty_rules?: string;
  projects_bank?: string;
  min_score?: number;
}

export interface SourceHealthItem {
  source: string;
  label: string;
  enabled: boolean;
  runs: number;
  total_fetched: number;
  total_errors?: number;
  last_fetched: number;
  last_error: string;
  last_run: string;
  collected?: number;
  matched?: number;
  applied?: number;
  health_code?: SourceHealthCode | string;
  health_label?: string;
  rejected_count?: number;
}

export interface GuiFormState {
  provider_label: string;
  api_key: string;
  model: string;
  base_url: string;
  llm_providers: LlmProviderCard[];
  telegram_bot_token: string;
  telegram_chat_id: string;
  tz_offset_hours: number;

  profile_id: string;
  profile_name: string;
  profile_enabled: boolean;
  language: "ru" | "en";
  bio: string;
  email: string;
  portfolio_url: string;
  telegram_contact: string;
  whatsapp_contact: string;
  salary_expectation: string;
  languages: Record<string, string>;
  excluded_projects_for_letters: string[];
  non_target_roles: string[];
  learning_rules: LearningRule[];
  honesty_rules: string;
  projects_bank: string;
  skill_tiers: SkillTiers;
  real_cases: string;
  facts: CandidateFacts;
  must_have: string[];
  nice_to_have: string[];
  deal_breakers: string[];
  custom_instructions: string;
  queries: string[];
  fulltext_queries: string[];
  tg_keywords: string[];
  stop_words_title: string[];
  company_blacklist: string[];
  remote_only: boolean;
  allowed_office_cities: string[];
  min_salary: number | null;
  salary_currency: string;
  min_score: number;
  max_ai_per_run: number;
  strict_precheck: boolean;
  enabled_sources: Record<string, boolean>;
  telegram_channels: string[];
  gender_mode?: GenderMode;
  target_market?: TargetMarket;
  target_language?: TargetLanguage;
  profession_domain?: ProfessionDomain;
  notify_desktop?: boolean;
  notify_telegram?: boolean;
  notify_sound?: boolean;
}

export interface DeadProviderInfo {
  reason: string;
  model?: string;
  marked_at?: string;
}

export interface AppStateResponse {
  state: GuiFormState;
  learning_rules: LearningRule[];
  letter_examples: LetterExample[];
  unreflected_feedback_count: number;
  auto_reflection_threshold: number;
  dead_providers: Record<string, DeadProviderInfo>;
  profiles: ProfileSummary[];
  source_health: SourceHealthItem[];
  providers: string[];
  presets: Record<string, [string, string, string]>;
  models: Record<string, string[]>;
  llm_catalog: Record<string, LlmCatalogItem>;
  sources: [string, string][];
  default_tz_offset: number;
  build_badge: string;
  project_root: string;
}

export interface EmployerInfo {
  trusted?: boolean;
  accredited_it?: boolean;
  open_vacancies?: number;
  area?: string;
  industries?: string[];
  site_url?: string;
  rating?: number | string;
  reviews_count?: number;
}

export interface ScoreBreakdown {
  stack_tasks?: number;
  experience_level?: number;
  conditions_fit?: number;
  company_clarity?: number;
}

export interface DeepAudit {
  verdict?: AuditVerdict | string;
  verdict_label?: string;
  tldr?: string;
  employer_summary?: string;
  employer_info?: EmployerInfo;
  employer_positives?: string[];
  reality_check?: string;
  red_flags?: string[];
  must_have_gaps?: string[];
  nice_to_have_gaps?: string[];
  honest_fit?: string[];
  questions_for_hr?: string[];
  application_requirements?: string[];
  score_breakdown?: ScoreBreakdown;
  honest_cover_letter?: string;
  llm_model?: string;
}

export interface VacancyItem {
  id: number;
  profile_id: string;
  source: string;
  external_id?: string;
  title: string;
  company: string;
  salary: string;
  location: string;
  url: string;
  description: string;
  contacts?: string;
  score: number;
  summary: string;
  pros: string;
  cons: string;
  red_flags: string;
  ats_gaps?: string;
  cover_letter: string;
  original_cover_letter?: string;
  cover_letter_model?: string;
  has_test?: boolean | number;
  has_apply_checklist?: boolean | number;
  apply_checklist?: string[];
  letter_warnings?: string[];
  deep_audit_json?: string | DeepAudit;
  audit_verdict?: AuditVerdict | string;
  interview_prep?: string | InterviewPrepData | null;
  duplicate_group_id?: string | null;
  duplicate_count?: number;
  duplicate_siblings?: DuplicateSibling[];
  user_status: UserVacancyStatus;
  feedback_reason?: string;
  applied_at?: string | null;
  published_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface SchedulerInfo {
  configured: boolean;
  next_run: string;
  task_name?: string;
  status?: string;
  platform?: string;
}

export interface VacanciesResponse {
  mode: "db" | "dry_run";
  sort: "urgent" | "score" | "newest";
  has_db: boolean;
  has_dry_run: boolean;
  items: VacancyItem[];
  counts: Record<string, number>;
  filtered_counts?: Record<string, number>;
  funnel_summary?: Record<string, number>;
  scheduler_info?: SchedulerInfo;
  borderline_count?: number;
  awaiting_followup_count?: number;
  last_check_at?: string;
  suspicious_count: number;
  high_risk_count: number;
  flagged_count: number;
  strict_precheck: boolean;
  sources: string[];
  total: number;
  matching_count: number;
  new_matching_count: number;
  profile_min_score: number;
  profile_names: Record<string, string>;
}

export interface AiTaskStep {
  text: string;
  state: "pending" | "active" | "done";
}

export interface AiTaskSnapshot<TResult = Record<string, unknown>> {
  task_id: string;
  status: "running" | "done" | "error";
  percent: number;
  stage: string;
  steps: AiTaskStep[];
  result: TResult | null;
  error: string;
}

export interface TgPollerStatus {
  ok?: boolean;
  running: boolean;
  pid: number | null;
  autostart: boolean;
  configured: boolean;
  pythonw_path?: string;
  log_path?: string;
  message?: string;
  error?: string;
}

export interface LogsResponse {
  running: boolean;
  logs: string[];
}

/* ==================== КОНТРАКТЫ API v4.0 ==================== */

export interface DuplicateSibling {
  id?: number;
  vacancy_id?: number;
  source: string;
  url: string;
  salary?: string;
  title?: string;
  company?: string;
  location?: string;
  published_at?: string | null;
  score?: number;
}

export interface VacancyDuplicatesResponse {
  ok?: boolean;
  vacancy_id?: number;
  duplicate_group_id?: string | null;
  duplicate_count: number;
  duplicate_siblings: DuplicateSibling[];
}

export interface MarketSkillItem {
  skill: string;
  count: number;
  share_pct: number;
  in_profile: boolean;
}

export interface MarketFunnel {
  inbox: number;
  applied: number;
  interview: number;
  offer: number;
  rejected?: number;
}

export interface SourceFunnelItem {
  source: string;
  label: string;
  collected: number;
  matched: number;
  applied: number;
  interview: number;
  offer: number;
}

export interface OllamaStatusInfo {
  active: boolean;
  model: string;
  status_label?: string;
}

export interface MarketInsightsResponse {
  ok?: boolean;
  profile_id?: string;
  total_analyzed: number;
  matching_count: number;
  avg_score?: number;
  salary_median_rub: number | null;
  salary_p25_rub: number | null;
  salary_p75_rub: number | null;
  salary_sample_count: number;
  ollama: OllamaStatusInfo;
  top_demanded_skills: MarketSkillItem[];
  funnel: MarketFunnel;
  source_funnel: SourceFunnelItem[];
  updated_at?: string;
}

export interface ResumePhrasingItem {
  id: string;
  title: string;
  phrase: string;
  reason?: string;
  skill?: string;
}

export interface ResumeQuerySuggestion {
  query: string;
  reason?: string;
  count?: number;
}

export interface ResumeMissingSkillItem {
  skill: string;
  count?: number;
  share_pct?: number;
  note?: string;
}

export interface ResumeRecommendationsResponse {
  ok?: boolean;
  profile_id?: string;
  summary?: string;
  suggested_honest_phrasing: ResumePhrasingItem[];
  query_suggestions: ResumeQuerySuggestion[];
  missing_skills: ResumeMissingSkillItem[];
  llm_model?: string;
}

export interface InterviewPrepQA {
  question: string;
  honest_answer: string;
  focus_point?: string;
}

export interface InterviewPrepGap {
  topic: string;
  advice: string;
}

export interface InterviewPrepData {
  summary?: string;
  questions_and_answers: InterviewPrepQA[];
  talking_points: string[];
  test_task_tips?: string[];
  weak_spots: InterviewPrepGap[];
  questions_for_hr: string[];
  raw_markdown?: string;
  llm_model?: string;
  generated_at?: string;
}

export interface InterviewPrepResponse {
  ok?: boolean;
  vacancy_id?: number;
  prep: InterviewPrepData;
  vacancy?: VacancyItem;
  llm_model?: string;
}

/* ==================== КОНТРАКТЫ API v4.1 (ЭКСПОРТ / ИМПОРТ КЛЮЧЕЙ) ==================== */

export interface KeysBundleProviderSummary {
  id: string;
  label: string;
  count: number;
}

export interface KeysBundleSummary {
  created_at: string;
  app_version: string;
  llm_providers: KeysBundleProviderSummary[];
  total_llm_keys?: number;
  gemini_keys_count?: number;
  has_llm_keys?: boolean;
  has_telegram: boolean;
  has_app_settings: boolean;
}

export interface KeysBundleExportResponse {
  ok: boolean;
  filename: string;
  content: string;
  summary: KeysBundleSummary;
}

export interface KeysBundlePreviewResponse {
  ok: boolean;
  summary: KeysBundleSummary;
}

export interface KeysBundleImportResponse {
  ok: boolean;
  applied: {
    llm_keys_count: number;
    providers: KeysBundleProviderSummary[];
    telegram_updated: boolean;
    settings_updated: boolean;
  };
}

/* ==================== КОНТРАКТЫ API v4.2 ==================== */

export interface SourceRejectionReasonSummary {
  code: string;
  label: string;
  count: number;
}

export interface RejectedVacancyItem {
  id: number;
  title: string;
  company: string;
  source: string;
  salary_text?: string;
  reason_code: string;
  reason_label: string;
  score: number;
  url?: string;
}

export interface SourceRejectionsResponse {
  ok: boolean;
  source?: string;
  total_rejected: number;
  by_reason: SourceRejectionReasonSummary[];
  items: RejectedVacancyItem[];
}

export interface RestoreVacancyResponse {
  ok: boolean;
  id: number;
}

export interface CompanyBlacklistV4Response {
  ok: boolean;
  company_blacklist: string[];
}

export interface ManualImportVacancyRequest {
  title?: string;
  company?: string;
  url?: string;
  raw_text: string;
  profile_id?: string;
}

export interface ManualImportVacancyResponse {
  ok: boolean;
  vacancy_id: number;
  score: number;
  summary: string;
}

export interface MarketPresetRequest {
  target_market: TargetMarket;
  target_language: TargetLanguage;
  profession_domain: ProfessionDomain;
  profile_id?: string;
}

export interface MarketPresetResponse {
  ok: boolean;
  enabled_sources: Record<string, boolean>;
}

export interface ResumeStudioEdit {
  id: string;
  section: string;
  before: string;
  after: string;
  why: string;
  category?: string;
}

export interface ResumeStudioHighlightSkill {
  skill: string;
  frequency: number;
  why: string;
}

export interface ResumeStudioMarketGap {
  skill: string;
  frequency: number;
  note: string;
}

export interface ResumeStudioAuditResponse {
  ok: boolean;
  edits: ResumeStudioEdit[];
  highlight_skills: ResumeStudioHighlightSkill[];
  market_gaps: ResumeStudioMarketGap[];
  base_resume_text: string;
}

export interface ResumeStudioAssembleResponse {
  ok: boolean;
  assembled_text: string;
  applied_count: number;
}

export interface ResumeStudioExportDocxResponse {
  ok: boolean;
  filename: string;
  content_b64: string;
}

export interface ResumeStudioBuildFromScratchRequest {
  target_role: string;
  experience_notes: string;
  skills_text: string;
  languages_text: string;
  education_text: string;
  gender_mode?: GenderMode;
  target_language?: TargetLanguage;
  profile_id?: string;
}

export interface ResumeStudioBuildFromScratchResponse {
  ok: boolean;
  resume_text: string;
  suggested_skills: string[];
}

export interface ResumeStudioApplyProfileResponse {
  ok: boolean;
}

/* ==================== КОНТРАКТЫ API v4.3 (АВТООБНОВЛЕНИЕ) ==================== */

export interface UpdateStatusResponse {
  ok: boolean;
  current_version: string;
  latest_version: string;
  update_available: boolean;
  dismissed: boolean;
  release_url: string;
  release_notes: string;
  asset_name: string;
  asset_size: number;
  can_auto_apply: boolean;
  reason?: string;
  block_reason: string;
  checked_at: string;
  error?: string;
}

export interface UpdateDismissResponse {
  ok: boolean;
  dismissed_version: string;
}

export interface UpdateApplyResponse {
  ok: boolean;
  status: string;
  version?: string;
  backup_dir?: string;
  reason?: string;
  error?: string;
}

/* ==================== КОНТРАКТЫ API v4.3 (КЛИППЕР И СИМУЛЯТОР СОБЕСЕДОВАНИЙ) ==================== */

export interface ClipperPingResponse {
  ok: boolean;
  app: string;
  version: string;
  active_profile: string;
  active_profile_id: string;
}

export interface DetectedBrowser {
  id: string;
  name: string;
  exe_path: string;
  extensions_url: string;
  is_default: boolean;
  is_installed: boolean;
}

export interface ClipperInstallInfoResponse {
  ok: boolean;
  extension_exists: boolean;
  extension_path: string;
  browsers: DetectedBrowser[];
  any_installed: boolean;
  port: number;
}

export interface ClipperInstallLaunchResponse {
  ok: boolean;
  browser_id?: string;
  browser_name?: string;
  extensions_url?: string;
  extension_path?: string;
  clipboard_copied?: boolean;
  folder_opened?: boolean;
  error?: string;
}

export interface ClipperOpenFolderResponse {
  ok: boolean;
  extension_path?: string;
  folder_opened?: boolean;
  error?: string;
}

export type SimulatorMode = "warmup" | "hr" | "tech" | "tricky";
export type HrReplyTone = "short" | "confident" | "clarify";

export interface SimulatorTranscribePayload {
  audio_b64: string;
  mime_type: string;
  language?: "ru" | "en";
}

export interface SimulatorTranscribeResponse {
  ok: boolean;
  text: string;
  provider: "groq" | "gemini";
  error?: string;
}

export interface SimulatorQuestionPayload {
  vacancy_id?: number | null;
  vacancy?: {
    title?: string;
    company?: string;
  };
  profile_id?: string;
  mode: SimulatorMode;
  history: string[];
  gender_mode?: GenderMode;
  target_language?: TargetLanguage;
}

export interface SimulatorQuestionResponse {
  ok: boolean;
  question_id: string;
  mode: SimulatorMode;
  question: string;
  what_they_check: string;
  hint: string;
}

export interface SimulatorEvaluatePayload {
  vacancy_id?: number | null;
  vacancy?: {
    title?: string;
    company?: string;
  };
  profile_id?: string;
  mode?: SimulatorMode;
  question: string;
  user_answer: string;
  gender_mode?: GenderMode;
  target_language?: TargetLanguage;
}

export interface SimulatorEvaluateResponse {
  ok: boolean;
  score_10: number;
  strengths: string[];
  gaps: string[];
  improved_answer: string;
  next_tip: string;
}

export interface HrReplyItem {
  tone: HrReplyTone;
  label: string;
  text: string;
}

export interface HrReplySuggestPayload {
  vacancy_id?: number | null;
  vacancy?: {
    title?: string;
    company?: string;
  };
  profile_id?: string;
  hr_message: string;
  user_goal?: string;
  gender_mode?: GenderMode;
  target_language?: TargetLanguage;
}

export interface HrReplySuggestResponse {
  ok: boolean;
  detected_topic: string;
  red_flags: string[];
  replies: HrReplyItem[];
}
