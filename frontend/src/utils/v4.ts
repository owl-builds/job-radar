import type {
  DuplicateSibling,
  InterviewPrepData,
  InterviewPrepGap,
  InterviewPrepQA,
  MarketInsightsResponse,
  MarketSkillItem,
  ResumeMissingSkillItem,
  ResumePhrasingItem,
  ResumeQuerySuggestion,
  ResumeRecommendationsResponse,
  SourceFunnelItem,
  VacancyItem,
} from "../api/types";
import { cleanDisplaySalary, formatSourceLabel } from "./vacancy";

type UnknownRec = Record<string, unknown>;

function asRecord(val: unknown): UnknownRec {
  return val && typeof val === "object" && !Array.isArray(val) ? (val as UnknownRec) : {};
}

function asNum(val: unknown, fallback = 0): number {
  if (typeof val === "number" && Number.isFinite(val)) return val;
  if (typeof val === "string" && val.trim() !== "") {
    const n = Number(val);
    if (Number.isFinite(n)) return n;
  }
  return fallback;
}

function asNullableNum(val: unknown): number | null {
  if (val === null || val === undefined || val === "") return null;
  const n = Number(val);
  return Number.isFinite(n) && n > 0 ? Math.round(n) : null;
}

/**
 * Убирает эмодзи и длинные/средние тире из текстов, приходящих от бэкенда или LLM,
 * чтобы весь UI оставался в едином спокойном стиле v3/v4.
 */
export function sanitizeUiText(raw: unknown): string {
  return String(raw ?? "")
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
    .replace(/[\u2012-\u2015\u2212]/g, "-")
    .replace(/\s+/g, " ")
    .trim();
}

export function sanitizeMultilineText(raw: unknown): string {
  return String(raw ?? "")
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\r\n/g, "\n")
    .trim();
}

export function formatRubAmount(amount: number | null | undefined): string {
  if (amount == null || !Number.isFinite(amount) || amount <= 0) return "";
  const rounded = Math.round(amount);
  const spaced = rounded.toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return `${spaced} ₽`;
}

export function formatRubCompactK(amount: number | null | undefined): string {
  if (amount == null || !Number.isFinite(amount) || amount <= 0) return "";
  if (amount >= 10000) {
    return `${Math.round(amount / 1000)} тыс. ₽`;
  }
  return formatRubAmount(amount);
}

export function formatDuplicateBadgeLabel(otherCount: number): string {
  const n = Math.max(1, Math.round(otherCount));
  if (n % 10 === 1 && n % 100 !== 11) {
    return `Ещё на ${n} площадке`;
  }
  return `Ещё на ${n} площадках`;
}

export function normalizeDuplicateSiblings(
  rawList: unknown,
  activeVacancy?: Pick<VacancyItem, "id" | "url" | "source"> | null,
): DuplicateSibling[] {
  if (!Array.isArray(rawList)) return [];
  const activeUrl = String(activeVacancy?.url || "").trim().toLowerCase();
  const activeId = activeVacancy?.id;
  const seen = new Set<string>();
  const out: DuplicateSibling[] = [];

  for (const item of rawList) {
    const rec = asRecord(item);
    const url = String(rec.url || "").trim();
    const id = rec.id !== undefined ? asNum(rec.id, 0) || undefined : rec.vacancy_id !== undefined ? asNum(rec.vacancy_id, 0) || undefined : undefined;
    const source = String(rec.source || "").trim();
    if (!url && !source) continue;
    if (activeId && id && id === activeId) continue;
    if (activeUrl && url && url.toLowerCase() === activeUrl) continue;

    const dedupKey = `${source.toLowerCase()}|${url.toLowerCase()}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    out.push({
      id,
      vacancy_id: id,
      source,
      url,
      salary: cleanDisplaySalary(String(rec.salary || "")),
      title: sanitizeUiText(rec.title || ""),
      company: sanitizeUiText(rec.company || ""),
      location: sanitizeUiText(rec.location || ""),
      published_at: typeof rec.published_at === "string" ? rec.published_at : null,
      score: rec.score !== undefined ? asNum(rec.score, 0) : undefined,
    });
  }

  return out;
}

export function normalizeMarketInsights(raw: unknown): MarketInsightsResponse {
  const root = asRecord(raw);
  const insightsObj = asRecord(root.insights);
  const stats = asRecord(root.stats || insightsObj.stats);
  const salaryObj = asRecord(root.salary || insightsObj.salary);
  const funnelRaw = asRecord(
    insightsObj.funnel || root.funnel || root.funnel_summary || root.counts || root.stages,
  );
  const ollamaRaw = asRecord(root.ollama || root.ollama_status || root.local_llm || root.local_fallback);

  const totalAnalyzed = asNum(
    insightsObj.total_analyzed ??
      root.total_analyzed ??
      root.analyzed_count ??
      root.analyzed_vacancies ??
      root.total_vacancies ??
      root.total ??
      stats.scored ??
      stats.total,
    0,
  );

  const matchingCount = asNum(
    root.matching_count ??
      insightsObj.matched_count ??
      root.matching_vacancies ??
      root.matched_count ??
      root.matched ??
      funnelRaw.matching ??
      stats.matched,
    0,
  );

  const avgScoreRaw = root.avg_score ?? insightsObj.avg_score ?? stats.avg_score;
  const avgScore =
    avgScoreRaw !== undefined && avgScoreRaw !== null ? asNum(avgScoreRaw, 0) : undefined;

  const salaryMedian = asNullableNum(
    insightsObj.salary_median_rub ??
      root.salary_median_rub ??
      root.median_salary_rub ??
      salaryObj.median_rub ??
      salaryObj.median,
  );
  const salaryP25 = asNullableNum(
    insightsObj.salary_p25_rub ?? root.salary_p25_rub ?? salaryObj.p25_rub ?? salaryObj.p25,
  );
  const salaryP75 = asNullableNum(
    insightsObj.salary_p75_rub ?? root.salary_p75_rub ?? salaryObj.p75_rub ?? salaryObj.p75,
  );
  const salarySampleCount = asNum(
    insightsObj.salary_samples_count ??
      root.salary_samples_count ??
      root.salary_sample_count ??
      root.salary_count ??
      salaryObj.sample_count ??
      salaryObj.count,
    0,
  );

  const ollamaModel = sanitizeUiText(
    root.ollama_model ??
      ollamaRaw.recommended_model ??
      ollamaRaw.model ??
      ollamaRaw.active_model ??
      (Array.isArray(ollamaRaw.models) ? ollamaRaw.models[0] : ""),
  );

  const rawOllamaAvailable =
    typeof root.ollama_active === "boolean"
      ? root.ollama_active
      : typeof root.ollama_available === "boolean"
        ? root.ollama_available
        : Boolean(
            ollamaRaw.active ??
              ollamaRaw.available ??
              ollamaRaw.online ??
              (typeof ollamaRaw.status === "string" &&
                /active|online|ok|ready|активен/i.test(ollamaRaw.status)),
          );
  const ollamaActiveFlag = Boolean(rawOllamaAvailable && ollamaModel);

  const rawSkills = Array.isArray(insightsObj.top_demanded_skills)
    ? insightsObj.top_demanded_skills
    : Array.isArray(root.top_demanded_skills)
      ? root.top_demanded_skills
      : Array.isArray(root.demanded_skills)
        ? root.demanded_skills
        : Array.isArray(root.top_skill_gaps)
          ? root.top_skill_gaps
          : [];

  const skillsParsed: MarketSkillItem[] = [];
  for (const item of rawSkills) {
    const rec = asRecord(item);
    const skillName = sanitizeUiText(rec.skill ?? rec.name ?? rec.label ?? (typeof item === "string" ? item : ""));
    if (!skillName) continue;
    const count = asNum(rec.count ?? rec.mentions ?? rec.vacancies_count, 0);
    const explicitPct =
      rec.share_pct ?? rec.percent ?? rec.pct ?? rec.share;
    let sharePct = 0;
    if (explicitPct !== undefined && explicitPct !== null && explicitPct !== "") {
      const n = asNum(explicitPct, 0);
      sharePct = n > 0 && n <= 1 ? Math.round(n * 100) : Math.round(n);
    } else if (totalAnalyzed > 0 && count > 0) {
      sharePct = Math.min(100, Math.round((count / totalAnalyzed) * 100));
    }
    const inProfile = Boolean(
      rec.in_profile ?? rec.has_in_profile ?? rec.in_resume ?? rec.matched ?? rec.owned,
    );
    skillsParsed.push({
      skill: skillName,
      count,
      share_pct: sharePct,
      in_profile: inProfile,
    });
  }

  // Воронка: Подходящие входящие -> Отклики -> Собеседования -> Офферы
  const rawAppliedBucket = asNum(funnelRaw.applied ?? funnelRaw.sent, 0);
  const rawInterview = asNum(
    funnelRaw.interview ?? funnelRaw.interviews ?? root.interview_count,
    0,
  );
  const rawOffer = asNum(
    funnelRaw.offer ?? funnelRaw.offers ?? root.offer_count,
    0,
  );
  const rawRejected = asNum(
    funnelRaw.rejected ?? root.rejected_count,
    0,
  );
  const cumulativeAppliedRaw = insightsObj.applied_count ?? root.applied_count;
  const funnelApplied =
    cumulativeAppliedRaw !== undefined && cumulativeAppliedRaw !== null
      ? Math.max(asNum(cumulativeAppliedRaw, 0), rawAppliedBucket + rawInterview + rawOffer)
      : rawAppliedBucket + rawInterview + rawOffer + rawRejected;
  const funnelInbox = Math.max(
    matchingCount > 0
      ? matchingCount
      : asNum(funnelRaw.matching ?? root.inbox_count ?? funnelRaw.inbox, 0),
    funnelApplied,
  );

  const rawSources = Array.isArray(insightsObj.source_funnel)
    ? insightsObj.source_funnel
    : Array.isArray(root.source_funnel)
      ? root.source_funnel
      : Array.isArray(root.sources)
        ? root.sources
        : [];

  const sourceFunnel: SourceFunnelItem[] = [];
  for (const row of rawSources) {
    const rec = asRecord(row);
    const sourceKey = String(rec.source ?? rec.key ?? rec.name ?? "").trim();
    if (!sourceKey) continue;
    sourceFunnel.push({
      source: sourceKey,
      label: sanitizeUiText(rec.label || formatSourceLabel(sourceKey)),
      collected: asNum(rec.collected ?? rec.total ?? rec.fetched ?? rec.total_fetched, 0),
      matched: asNum(rec.matched ?? rec.matching ?? rec.relevant, 0),
      applied: asNum(rec.applied ?? rec.sent, 0),
      interview: asNum(rec.interview ?? rec.interviews, 0),
      offer: asNum(rec.offer ?? rec.offers, 0),
    });
  }

  sourceFunnel.sort((a, b) => {
    if (b.applied !== a.applied) return b.applied - a.applied;
    if (b.matched !== a.matched) return b.matched - a.matched;
    return b.collected - a.collected;
  });

  return {
    ok: root.ok !== false,
    profile_id: typeof root.profile_id === "string" ? root.profile_id : undefined,
    total_analyzed: totalAnalyzed,
    matching_count: matchingCount,
    avg_score: avgScore,
    salary_median_rub: salaryMedian,
    salary_p25_rub: salaryP25,
    salary_p75_rub: salaryP75,
    salary_sample_count: salarySampleCount,
    ollama: {
      active: ollamaActiveFlag,
      model: ollamaModel,
      status_label: sanitizeUiText(ollamaRaw.status_label || root.ollama_status_label || ""),
    },
    top_demanded_skills: skillsParsed,
    funnel: {
      inbox: funnelInbox,
      applied: funnelApplied,
      interview: rawInterview,
      offer: rawOffer,
      rejected: rawRejected,
    },
    source_funnel: sourceFunnel,
    updated_at: typeof root.updated_at === "string" ? root.updated_at : undefined,
  };
}

export function normalizeResumeRecommendations(raw: unknown): ResumeRecommendationsResponse {
  const root = asRecord(raw);
  const data = asRecord(root.recommendations || root.data || root);

  const rawPhrasings = Array.isArray(data.suggested_honest_phrasing)
    ? data.suggested_honest_phrasing
    : Array.isArray(data.wording_improvements)
      ? data.wording_improvements
      : Array.isArray(data.honest_phrasing)
        ? data.honest_phrasing
        : Array.isArray(data.phrasing_suggestions)
          ? data.phrasing_suggestions
          : [];

  const phrasings: ResumePhrasingItem[] = [];
  rawPhrasings.forEach((item, idx) => {
    if (typeof item === "string") {
      const cleaned = sanitizeMultilineText(item);
      if (cleaned) {
        phrasings.push({
          id: `phrase-${idx}`,
          title: `Рекомендация ${idx + 1}`,
          phrase: cleaned,
        });
      }
      return;
    }
    const rec = asRecord(item);
    const phrase = sanitizeMultilineText(
      rec.suggested_honest_phrasing ??
        rec.phrasing ??
        rec.phrase ??
        rec.suggested ??
        rec.suggested_phrasing ??
        rec.text ??
        rec.rewrite ??
        "",
    );
    if (!phrase) return;
    const skill = sanitizeUiText(rec.skill ?? rec.target_skill ?? "");
    const title = sanitizeUiText(
      rec.current_topic ??
        rec.title ??
        rec.section ??
        rec.area ??
        (skill ? `Усиление по навыку: ${skill}` : `Формулировка ${idx + 1}`),
    );
    const reason = sanitizeUiText(rec.reason ?? rec.why ?? rec.context ?? rec.evidence ?? "");
    phrasings.push({
      id: `phrase-${idx}`,
      title,
      phrase,
      reason: reason || undefined,
      skill: skill || undefined,
    });
  });

  const rawQueries = Array.isArray(data.query_suggestions)
    ? data.query_suggestions
    : Array.isArray(data.suggested_queries)
      ? data.suggested_queries
      : Array.isArray(data.new_queries)
        ? data.new_queries
        : [];

  const queries: ResumeQuerySuggestion[] = [];
  const seenQueries = new Set<string>();
  for (const item of rawQueries) {
    if (typeof item === "string") {
      const q = sanitizeUiText(item);
      if (q && !seenQueries.has(q.toLowerCase())) {
        seenQueries.add(q.toLowerCase());
        queries.push({ query: q });
      }
      continue;
    }
    const rec = asRecord(item);
    const q = sanitizeUiText(rec.query ?? rec.text ?? rec.title ?? rec.phrase ?? "");
    if (!q || seenQueries.has(q.toLowerCase())) continue;
    seenQueries.add(q.toLowerCase());
    const reason = sanitizeUiText(rec.reason ?? rec.why ?? rec.note ?? "");
    const countRaw = rec.count ?? rec.expected_matches ?? rec.mentions;
    queries.push({
      query: q,
      reason: reason || undefined,
      count: countRaw !== undefined ? asNum(countRaw, 0) : undefined,
    });
  }

  const rawMissing = Array.isArray(data.missing_skills)
    ? data.missing_skills
    : Array.isArray(data.missing_high_demand)
      ? data.missing_high_demand
      : Array.isArray(data.top_missing_skills)
        ? data.top_missing_skills
        : Array.isArray(data.demanded_skills)
          ? data.demanded_skills
          : Array.isArray(data.skill_gaps)
            ? data.skill_gaps
            : [];

  const missingSkills: ResumeMissingSkillItem[] = [];
  const seenSkills = new Set<string>();
  for (const item of rawMissing) {
    if (typeof item === "string") {
      const s = sanitizeUiText(item);
      if (s && !seenSkills.has(s.toLowerCase())) {
        seenSkills.add(s.toLowerCase());
        missingSkills.push({ skill: s });
      }
      continue;
    }
    const rec = asRecord(item);
    const s = sanitizeUiText(rec.skill ?? rec.name ?? rec.label ?? "");
    if (!s || seenSkills.has(s.toLowerCase())) continue;
    seenSkills.add(s.toLowerCase());
    missingSkills.push({
      skill: s,
      count: rec.count !== undefined ? asNum(rec.count, 0) : undefined,
      share_pct: rec.share_pct !== undefined ? Math.round(asNum(rec.share_pct, 0)) : undefined,
      note: sanitizeUiText(rec.note ?? rec.recommendation ?? rec.advice ?? "") || undefined,
    });
  }

  return {
    ok: root.ok !== false,
    profile_id: typeof root.profile_id === "string" ? root.profile_id : undefined,
    summary: sanitizeUiText(data.summary ?? data.headline ?? data.overview ?? root.summary ?? "") || undefined,
    suggested_honest_phrasing: phrasings,
    query_suggestions: queries,
    missing_skills: missingSkills,
    llm_model: sanitizeUiText(root.llm_model ?? data.llm_model ?? "") || undefined,
  };
}

function parseInterviewPrepMarkdown(md: string): InterviewPrepData {
  const clean = sanitizeMultilineText(md);
  const qa: InterviewPrepQA[] = [];
  const talkingPoints: string[] = [];
  const weakSpots: InterviewPrepGap[] = [];
  const questionsForHr: string[] = [];

  type Bucket = "none" | "questions" | "points" | "gaps" | "hr";
  let bucket: Bucket = "none";
  const gapLines: string[] = [];

  for (const rawLine of clean.split("\n")) {
    const line = rawLine.trim();
    if (!line) continue;
    if (/^#{1,4}\s*/.test(line)) {
      const h = line.replace(/^#{1,4}\s*/, "").toLowerCase();
      if (/вопрос\w*\s+работодател|вопрос\w*\s+(к\s+|для\s+)?hr|спросить/i.test(h)) {
        bucket = "hr";
      } else if (/вероятн|собеседован|техническ|вопрос/i.test(h)) {
        bucket = "questions";
      } else if (/подсветить|опыт|кейс|тезис|сильн/i.test(h)) {
        bucket = "points";
      } else if (/пробел|узк|риск|слаб/i.test(h)) {
        bucket = "gaps";
      }
      continue;
    }

    const bulletClean = line.replace(/^([•\-*]|\d+[.)])\s+/, "").trim();
    if (!bulletClean) continue;

    if (bucket === "questions") {
      qa.push({ question: bulletClean, honest_answer: "" });
    } else if (bucket === "points") {
      talkingPoints.push(bulletClean);
    } else if (bucket === "gaps") {
      gapLines.push(bulletClean);
    } else if (bucket === "hr") {
      questionsForHr.push(bulletClean);
    } else {
      talkingPoints.push(bulletClean);
    }
  }

  for (const gl of gapLines) {
    const colonIdx = gl.indexOf(":");
    if (colonIdx > 3 && colonIdx < 56) {
      weakSpots.push({
        topic: gl.slice(0, colonIdx).trim(),
        advice: gl.slice(colonIdx + 1).trim(),
      });
    } else {
      weakSpots.push({
        topic: "Как закрыть пробел",
        advice: gl,
      });
    }
  }

  return {
    questions_and_answers: qa,
    talking_points: talkingPoints,
    weak_spots: weakSpots,
    questions_for_hr: questionsForHr,
    raw_markdown: clean,
  };
}

export function parseInterviewPrep(raw: unknown): InterviewPrepData | null {
  if (!raw) return null;

  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
      try {
        const parsed = JSON.parse(trimmed);
        return parseInterviewPrep(parsed);
      } catch {
        // Fallback к Markdown ниже
      }
    }
    const fromMd = parseInterviewPrepMarkdown(trimmed);
    const hasAnything =
      fromMd.questions_and_answers.length > 0 ||
      fromMd.talking_points.length > 0 ||
      fromMd.weak_spots.length > 0 ||
      fromMd.questions_for_hr.length > 0;
    return hasAnything ? fromMd : null;
  }

  const root = asRecord(raw);
  // Распаковка вложенных обёрток prep / interview_prep / data
  const nested = root.prep ?? root.interview_prep ?? root.data;
  if (nested && typeof nested === "string") {
    const fromNested = parseInterviewPrep(nested);
    if (fromNested && typeof root.llm_model === "string") {
      fromNested.llm_model = sanitizeUiText(root.llm_model);
    }
    return fromNested;
  }
  const src = nested && typeof nested === "object" && !Array.isArray(nested) ? asRecord(nested) : root;

  const qa: InterviewPrepQA[] = [];
  const rawQa =
    src.questions_and_answers ??
    src.qa ??
    src.likely_questions ??
    src.interview_questions ??
    src.technical_questions ??
    src.questions;

  if (Array.isArray(rawQa)) {
    for (const item of rawQa) {
      if (typeof item === "string") {
        const q = sanitizeUiText(item);
        if (q) qa.push({ question: q, honest_answer: "" });
        continue;
      }
      const rec = asRecord(item);
      const question = sanitizeUiText(rec.question ?? rec.q ?? rec.prompt ?? rec.topic ?? "");
      const answer = sanitizeMultilineText(
        rec.honest_answer ??
          rec.honest_answer_angle ??
          rec.answer ??
          rec.suggested_answer ??
          rec.a ??
          rec.strategy ??
          rec.talking_point ??
          "",
      );
      const focusPoint = sanitizeUiText(rec.focus_point ?? rec.angle ?? rec.hint ?? rec.evidence ?? "");
      if (question || answer) {
        qa.push({
          question: question || "Вероятный вопрос",
          honest_answer: answer,
          focus_point: focusPoint || undefined,
        });
      }
    }
  }

  const talkingPoints: string[] = [];
  const rawPoints = src.talking_points ?? src.strengths ?? src.key_cases ?? src.highlights;
  if (Array.isArray(rawPoints)) {
    for (const pt of rawPoints) {
      const cleaned = sanitizeUiText(typeof pt === "string" ? pt : asRecord(pt).text ?? asRecord(pt).point ?? "");
      if (cleaned) talkingPoints.push(cleaned);
    }
  }

  const testTaskTips: string[] = [];
  const rawTips = src.test_task_tips ?? src.test_tips;
  if (Array.isArray(rawTips)) {
    for (const tip of rawTips) {
      const cleaned = sanitizeUiText(typeof tip === "string" ? tip : asRecord(tip).text ?? "");
      if (cleaned) testTaskTips.push(cleaned);
    }
  }

  const weakSpots: InterviewPrepGap[] = [];
  const rawGaps =
    src.weak_spots ??
    src.gap_talking_points ??
    src.gaps ??
    src.gap_mitigation ??
    src.risk_mitigation ??
    src.watchouts ??
    src.red_flags_to_clarify;

  if (typeof rawGaps === "string") {
    const cleaned = sanitizeMultilineText(rawGaps);
    if (cleaned) {
      weakSpots.push({ topic: "Как честно закрыть пробелы", advice: cleaned });
    }
  } else if (Array.isArray(rawGaps)) {
    for (const item of rawGaps) {
      if (typeof item === "string") {
        const cleaned = sanitizeUiText(item);
        if (cleaned) weakSpots.push({ topic: "Узкое место", advice: cleaned });
        continue;
      }
      const rec = asRecord(item);
      const topic = sanitizeUiText(rec.topic ?? rec.gap ?? rec.risk ?? rec.issue ?? rec.area ?? "Узкое место");
      const advice = sanitizeMultilineText(
        rec.advice ?? rec.how_to_answer ?? rec.mitigation ?? rec.honest_framing ?? rec.answer ?? rec.text ?? "",
      );
      if (advice || topic) {
        weakSpots.push({ topic, advice: advice || topic });
      }
    }
  }

  const questionsForHr: string[] = [];
  const rawHr =
    src.questions_for_hr ??
    src.questions_to_ask ??
    src.questions_to_hr ??
    src.questions_to_employer ??
    src.hr_questions ??
    src.smart_questions;
  if (Array.isArray(rawHr)) {
    for (const q of rawHr) {
      const cleaned = sanitizeUiText(typeof q === "string" ? q : asRecord(q).question ?? asRecord(q).text ?? "");
      if (cleaned) questionsForHr.push(cleaned);
    }
  }

  const summary = sanitizeUiText(
    src.summary ?? src.role_summary ?? src.focus ?? src.pitch ?? src.elevator_pitch ?? "",
  );
  const llmModel = sanitizeUiText(src.llm_model ?? root.llm_model ?? "");
  const generatedAt = typeof src.generated_at === "string" ? src.generated_at : undefined;

  if (
    qa.length === 0 &&
    talkingPoints.length === 0 &&
    testTaskTips.length === 0 &&
    weakSpots.length === 0 &&
    questionsForHr.length === 0 &&
    !summary
  ) {
    return null;
  }

  return {
    summary: summary || undefined,
    questions_and_answers: qa,
    talking_points: talkingPoints,
    test_task_tips: testTaskTips.length > 0 ? testTaskTips : undefined,
    weak_spots: weakSpots,
    questions_for_hr: questionsForHr,
    llm_model: llmModel || undefined,
    generated_at: generatedAt,
  };
}

export function formatInterviewPrepForCopy(
  vac: Pick<VacancyItem, "title" | "company">,
  prep: InterviewPrepData,
): string {
  const lines: string[] = [];
  lines.push(`Шпаргалка к собеседованию: ${vac.title}${vac.company ? ` (${vac.company})` : ""}`);

  if (prep.summary) {
    lines.push("", prep.summary);
  }

  if (prep.questions_and_answers.length > 0) {
    lines.push("", "Вероятные вопросы и честные ответы:");
    prep.questions_and_answers.forEach((item, idx) => {
      lines.push(`${idx + 1}. ${item.question}`);
      if (item.honest_answer) {
        lines.push(`   Ответ: ${item.honest_answer}`);
      }
      if (item.focus_point) {
        lines.push(`   На что опереться: ${item.focus_point}`);
      }
    });
  }

  if (prep.talking_points.length > 0) {
    lines.push("", "Сильные тезисы из вашего опыта:");
    for (const pt of prep.talking_points) {
      lines.push(`- ${pt}`);
    }
  }

  if (prep.weak_spots.length > 0) {
    lines.push("", "Узкие места и как честно на них отвечать:");
    for (const gap of prep.weak_spots) {
      if (gap.topic && gap.topic !== gap.advice) {
        lines.push(`- ${gap.topic}: ${gap.advice}`);
      } else {
        lines.push(`- ${gap.advice}`);
      }
    }
  }

  if (prep.questions_for_hr.length > 0) {
    lines.push("", "Вопросы к HR и нанимающему менеджеру:");
    prep.questions_for_hr.forEach((q, idx) => {
      lines.push(`${idx + 1}. ${q}`);
    });
  }

  if (prep.test_task_tips && prep.test_task_tips.length > 0) {
    lines.push("", "Если предложат тестовое задание:");
    for (const tip of prep.test_task_tips) {
      lines.push(`- ${tip}`);
    }
  }

  return lines.join("\n").trim();
}

export function detectBrowserTzOffsetHours(): number {
  try {
    const mins = -new Date().getTimezoneOffset();
    const hours = Math.round(mins / 60);
    if (hours >= -12 && hours <= 14) return hours;
  } catch {
    // ignore
  }
  return 3;
}

interface PyWebViewWindow extends Window {
  pywebview?: {
    api?: {
      save_file?: (filename: string, contentB64: string) => Promise<unknown> | unknown;
    };
  };
}

/**
 * Сохраняет base64-файл (.docx) через pywebview API (если доступен в десктоп-оболочке)
 * либо через стандартное скачивание Blob в браузере.
 */
export async function saveBase64File(
  filename: string,
  contentB64: string,
  mimeType = "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
): Promise<boolean> {
  const safeName = (filename || "resume.docx").trim();
  const win = window as PyWebViewWindow;

  if (win.pywebview?.api?.save_file) {
    try {
      const res = await win.pywebview.api.save_file(safeName, contentB64);
      if (res !== false) return true;
    } catch {
      // Переходим на fallback через Blob
    }
  }

  try {
    const binary = atob(contentB64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    const blob = new Blob([bytes], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = safeName;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    return true;
  } catch {
    return false;
  }
}

/**
 * Создаёт временный чистый лист резюме в document.body и открывает системный диалог
 * сохранения в PDF (@media print скрывает весь UI и печатает только этот лист).
 */
export function printResumeToPdf(resumeText: string, title?: string, subtitle?: string): void {
  const existing = document.getElementById("otklik-resume-print-sheet");
  if (existing) existing.remove();

  const sheet = document.createElement("div");
  sheet.id = "otklik-resume-print-sheet";
  sheet.className = "resume-print-sheet";

  if (title?.trim()) {
    const h1 = document.createElement("h1");
    h1.textContent = title.trim();
    sheet.appendChild(h1);
  }
  if (subtitle?.trim()) {
    const sub = document.createElement("div");
    sub.className = "resume-print-subtitle";
    sub.textContent = subtitle.trim();
    sheet.appendChild(sub);
  }
  const pre = document.createElement("div");
  pre.className = "resume-print-body";
  pre.textContent = resumeText;
  sheet.appendChild(pre);

  document.body.appendChild(sheet);

  const cleanup = () => {
    sheet.remove();
    window.removeEventListener("afterprint", cleanup);
  };
  window.addEventListener("afterprint", cleanup);
  window.print();
  // Запасная очистка, если afterprint не сработает в конкретном WebView
  window.setTimeout(() => {
    if (document.getElementById("otklik-resume-print-sheet")) {
      sheet.remove();
    }
  }, 60000);
}
