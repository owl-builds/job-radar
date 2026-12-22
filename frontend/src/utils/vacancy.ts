import type { DeepAudit, VacancyItem } from "../api/types";

export function parseDeepAudit(raw: string | DeepAudit | undefined | null): DeepAudit | null {
  if (!raw) return null;
  if (typeof raw === "object") return raw;
  const trimmed = String(raw).trim();
  if (!trimmed) return null;
  try {
    const parsed = JSON.parse(trimmed);
    return parsed && typeof parsed === "object" ? (parsed as DeepAudit) : null;
  } catch {
    return null;
  }
}

export function normalizeLetterCompare(text: string | undefined | null): string {
  return String(text ?? "")
    .replace(/\r\n/g, "\n")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export interface LetterPlaceholderMatch {
  token: string;
  index: number;
  length: number;
}

const PLACEHOLDER_RE =
  /\[(НАПИСАТЬ\s+ОТ\s+РУКИ[^\]]*|УКАЗАТЬ[_\s][^\]]*|ВСТАВИТЬ[_\s][^\]]*|ВАШ[А-ЯЁ_\s]*[^\]]*|ССЫЛКА[^\]]*|TELEGRAM[^\]]*|EMAIL[^\]]*|ИМЯ[^\]]*|TODO[^\]]*)\]/gi;

export function detectLetterPlaceholders(text: string): LetterPlaceholderMatch[] {
  const matches: LetterPlaceholderMatch[] = [];
  if (!text) return matches;
  PLACEHOLDER_RE.lastIndex = 0;
  let m: RegExpExecArray | null = PLACEHOLDER_RE.exec(text);
  while (m !== null) {
    matches.push({
      token: m[0],
      index: m.index,
      length: m[0].length,
    });
    m = PLACEHOLDER_RE.exec(text);
  }
  return matches;
}

export function formatSourceLabel(source: string | undefined): string {
  const s = String(source || "").trim();
  if (!s) return "";
  if (s.startsWith("tg:") || s.startsWith("telegram:")) {
    const ch = s.split(":", 2)[1]?.replace(/^@/, "") || "";
    return ch ? `@${ch}` : "Telegram";
  }
  const map: Record<string, string> = {
    hh: "hh.ru",
    hh_kz: "hh.kz",
    zarplata: "Зарплата.ру",
    habr: "Хабр Карьера",
    geekjob: "Geekjob",
    getmatch: "Getmatch",
    rabota: "Работа.ру",
    remotive: "Remotive",
    remoteok: "RemoteOK",
    arbeitnow: "Arbeitnow",
    jobicy: "Jobicy",
    weworkremotely: "WeWorkRemotely",
    manual: "Вручную",
    linkedin: "LinkedIn",
    telegram: "Telegram",
  };
  return map[s.toLowerCase()] || s;
}

export function cleanDisplaySalary(salary: string | undefined): string {
  const s = String(salary || "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/\s*-\s*/g, " - ")
    .replace(/\bRUB\b/gi, "₽")
    .trim();
  if (!s) return "";
  const low = s.toLowerCase();
  if (
    low === "не указана" ||
    low === "не указано" ||
    low === "см. пост" ||
    low === "см. описание" ||
    low === "-"
  ) {
    return "";
  }
  return s;
}

export function compactSidebarSalary(salary: string | undefined): string {
  const clean = cleanDisplaySalary(salary);
  if (!clean) return "";
  // Сокращаем "100 000 - 140 000 ₽ на руки" -> "100-140 тыс. ₽" для компактной строки сайдбара
  const mRange = clean.match(/(\d{2,3})\s*000\s*-\s*(\d{2,3})\s*000\s*(₽|руб\.?)/i);
  if (mRange) return `${mRange[1]}-${mRange[2]} тыс. ₽`;
  const mSingle = clean.match(/(?:от\s+)?(\d{2,3})\s*000\s*(₽|руб\.?)/i);
  if (mSingle) {
    const prefix = clean.toLowerCase().startsWith("от") ? "от " : "";
    return `${prefix}${mSingle[1]} тыс. ₽`;
  }
  return clean.replace(/\s+на руки|\s+до вычета.*/gi, "").trim();
}

export function formatRelativeFreshness(vac: Pick<VacancyItem, "published_at" | "created_at">): {
  text: string;
  title: string;
} {
  const raw = vac.published_at || vac.created_at || "";
  if (!raw) return { text: "", title: "" };
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) return { text: "", title: raw };

  const diffMs = Math.max(0, Date.now() - dt.getTime());
  const mins = Math.floor(diffMs / 60000);
  const hours = Math.floor(mins / 60);
  const days = Math.floor(hours / 24);

  const exact = dt.toLocaleString("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });

  if (mins < 60) return { text: mins <= 2 ? "только что" : `${mins} мин назад`, title: exact };
  if (hours < 24) return { text: `${hours} ч назад`, title: exact };
  if (days === 1) return { text: "вчера", title: exact };
  if (days < 30) return { text: formatDaysAgoRu(days), title: exact };
  return {
    text: dt.toLocaleDateString("ru-RU", { day: "2-digit", month: "2-digit" }),
    title: exact,
  };
}

export function getDaysSince(isoDate: string | null | undefined): number {
  if (!isoDate) return 0;
  const dt = new Date(isoDate);
  if (Number.isNaN(dt.getTime())) return 0;
  const diff = Date.now() - dt.getTime();
  return Math.max(0, Math.floor(diff / 86400000));
}

export function pluralDaysRu(days: number): string {
  const n = Math.abs(days) % 100;
  const n1 = n % 10;
  if (n > 10 && n < 20) return `${days} дней`;
  if (n1 === 1) return `${days} день`;
  if (n1 >= 2 && n1 <= 4) return `${days} дня`;
  return `${days} дней`;
}

export function formatDaysAgoRu(days: number): string {
  if (days <= 0) return "Сегодня";
  if (days === 1) return "Вчера";
  return `${pluralDaysRu(days)} назад`;
}

export function formatAppliedDate(isoDate: string | null | undefined): string {
  if (!isoDate) return "-";
  const dt = new Date(isoDate);
  if (Number.isNaN(dt.getTime())) return "-";
  return dt.toLocaleDateString("ru-RU", { day: "2-digit", month: "short" });
}

export function extractTimeHHMM(raw: string | null | undefined): string {
  const s = String(raw || "").trim();
  if (!s) return "";
  const m = s.match(/(\d{1,2}:\d{2})/);
  if (m) return m[1];
  const dt = new Date(s);
  if (!Number.isNaN(dt.getTime())) {
    return dt.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }
  return "";
}

export function getCompanyInitials(company: string | undefined): string {
  const cleaned = String(company || "")
    .replace(/[«»"'()[\],.]/g, " ")
    .replace(/\b(ооо|ао|пао|ип|зао|ooo|llc|inc|ltd)\b/gi, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "К";
  const words = cleaned.split(" ").filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return words[0].slice(0, 2).toUpperCase();
}

export interface MatchBadgeMeta {
  score: number;
  label: string;
  tone: "high" | "good" | "mid" | "low";
}

export function getMatchMeta(scoreRaw: number | undefined): MatchBadgeMeta {
  const score = Math.max(0, Math.min(100, Math.round(Number(scoreRaw || 0))));
  if (score >= 82) return { score, label: `${score}% совпадение`, tone: "high" };
  if (score >= 70) return { score, label: `${score}% совпадение`, tone: "good" };
  if (score >= 55) return { score, label: `${score}% совпадение`, tone: "mid" };
  return { score, label: `${score}% совпадение`, tone: "low" };
}

export function getVerdictLabel(verdict: string | undefined, customLabel?: string): {
  text: string;
  tone: "high" | "mid" | "danger" | "neutral";
} | null {
  const v = String(verdict || "").trim().toLowerCase();
  const cleanCustom = String(customLabel || "")
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
    .replace(/[\u2013\u2014]/g, "-")
    .trim();
  if (v === "clean") return { text: cleanCustom || "Надёжный работодатель", tone: "high" };
  if (v === "suspicious") return { text: cleanCustom || "Есть сомнения", tone: "mid" };
  if (v === "high_risk") return { text: cleanCustom || "Высокий риск", tone: "danger" };
  return null;
}

function normalizeForDedup(text: string): string {
  return text
    .toLowerCase()
    .replace(/ё/g, "е")
    .replace(/[^a-zа-я0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function toStemSet(norm: string): Set<string> {
  return new Set(
    norm
      .split(" ")
      .filter((w) => w.length > 2)
      .map((w) => (w.length > 5 ? w.slice(0, 5) : w)),
  );
}

function isNearDuplicate(existing: string[], candidate: string): boolean {
  const normCand = normalizeForDedup(candidate);
  if (!normCand) return true;
  const candStems = toStemSet(normCand);
  for (const prev of existing) {
    const normPrev = normalizeForDedup(prev);
    if (normPrev === normCand) return true;
    if (normPrev.includes(normCand) || normCand.includes(normPrev)) return true;
    if (candStems.size >= 3) {
      const prevStems = toStemSet(normPrev);
      let overlap = 0;
      for (const s of candStems) {
        if (prevStems.has(s)) overlap += 1;
      }
      const minLen = Math.min(candStems.size, prevStems.size);
      if (minLen > 0 && overlap / minLen >= 0.45) return true;
    }
  }
  return false;
}

function cleanFitLine(raw: string | undefined): string {
  return String(raw || "")
    .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
    .replace(/[\u2013\u2014]/g, "-")
    .replace(/^\s*\[(есть сомнения|высокий риск|риск|сомнения)\]\s*/i, "")
    .replace(/^\s*предпроверка\s*\([^)]*\)\s*:\s*/i, "")
    .replace(/^[•\-*]\s*/, "")
    .replace(/\s+/g, " ")
    .trim();
}

function capitalizeFirst(s: string): string {
  if (!s) return s;
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const NEGATIVE_PROS_RE =
  /(^|\s)(но|однако)(\s|,|$)|нет опыта|без опыта|менее\s+(одного|1|2|3|двух|тр[её]х)|выход[ия]т за рамки|превыша[ею]т|пробел|не хватает|недостаточн|слаб(ый|ое|ая)|отсутству[ею]т|сомнени|красн\w*\s+флаг|не подтвержд|ниже требуем|уступа[ею]т/i;

export function buildFitSummary(
  vac: VacancyItem,
  audit: DeepAudit | null,
): { pros: string[]; cautions: string[]; checklist: string[] } {
  const pros: string[] = [];
  const cautions: string[] = [];

  const pushPro = (raw: string | undefined) => {
    const cleaned = capitalizeFirst(cleanFitLine(raw));
    if (!cleaned || cleaned === "-" || cleaned.length < 4 || pros.length >= 4) return;
    if (NEGATIVE_PROS_RE.test(cleaned)) return;
    if (isNearDuplicate(pros, cleaned)) return;
    pros.push(cleaned);
  };

  const pushCaution = (raw: string | undefined) => {
    const cleaned = capitalizeFirst(
      cleanFitLine(raw)
        .replace(/^\s*пробелы(\s+в\s+требованиях)?\s*:\s*/i, "")
        .replace(/^\s*обязательные(\s+пробелы)?\s*:\s*/i, "")
        .trim(),
    );
    if (!cleaned || cleaned === "-" || cleaned.length < 4 || cautions.length >= 4) return;
    if (isNearDuplicate(cautions, cleaned)) return;
    cautions.push(cleaned);
  };

  if (audit?.employer_positives?.length) {
    for (const p of audit.employer_positives) pushPro(p);
  }
  if (vac.pros) {
    for (const part of String(vac.pros).split(/[;•\n]+/)) pushPro(part);
  }
  if (pros.length < 1 && audit?.tldr && !NEGATIVE_PROS_RE.test(audit.tldr)) {
    pushPro(audit.tldr);
  }
  if (pros.length < 1 && vac.summary && !NEGATIVE_PROS_RE.test(vac.summary)) {
    pushPro(vac.summary);
  }

  if (audit?.red_flags?.length) {
    for (const rf of audit.red_flags) pushCaution(rf);
  }
  if (vac.red_flags) {
    for (const part of String(vac.red_flags).split(/[;•\n]+/)) pushCaution(part);
  }
  if (vac.cons) {
    for (const part of String(vac.cons).split(/[;•\n]+/)) pushCaution(part);
  }
  if (audit?.must_have_gaps?.length) {
    for (const gap of audit.must_have_gaps) pushCaution(gap);
  }

  const rawChecklist =
    Array.isArray(vac.apply_checklist) && vac.apply_checklist.length > 0
      ? vac.apply_checklist
      : Array.isArray(audit?.application_requirements)
        ? audit.application_requirements
        : [];
  const checklist = rawChecklist
    .map((x) => cleanFitLine(String(x || "")))
    .filter(Boolean);
  const showChecklist =
    (Boolean(vac.has_apply_checklist) || (audit?.application_requirements?.length ?? 0) > 0) &&
    checklist.length > 0;

  return {
    pros,
    cautions,
    checklist: showChecklist ? checklist : [],
  };
}

export interface EmployerFitItem {
  text: string;
  kind: "match" | "learn";
}

const GAP_FIT_RE =
  /превыша|нет опыта|пробел|не хватает|вне рамок|отсутствует|менее\s+(одного|1|2|3|двух|тр[её]х)|однако|(^|\s)но(\s|,|$)|потребует|нужно подтянуть|новый инструмент|не использовал/i;

function humanizeHonestFitLine(raw: string): string {
  let s = cleanFitLine(raw);
  if (!s) return "";
  // Убираем канцелярское 1-е лицо («Имею практический опыт...», «Уверенно работаю с...»)
  s = s
    .replace(/^имею\s+(практический\s+|реальный\s+|подтвержд[ёе]нный\s+|коммерческий\s+)?опыт\s+/i, "Есть опыт ")
    .replace(/^не\s+имею\s+(подтвержд[ёе]нного\s+|коммерческого\s+|прямого\s+)?опыта\s+/i, "Потребует погружения: нет опыта ")
    .replace(/^уверенно\s+работаю\s+с\s+/i, "Уверенная практика: ")
    .replace(/^уверенно\s+владею\s+/i, "Уверенное владение: ")
    .replace(/^владею\s+/i, "В профиле подтверждено: ")
    .replace(/^умею\s+/i, "Есть практика: ")
    .replace(/^я\s+работаю\s+с\s+/i, "Работа с ")
    .replace(/^работаю\s+с\s+/i, "Практика с ");
  return capitalizeFirst(s);
}

/**
 * Формирует чистый список соответствия опыту для вкладки «О работодателе»
 * без канцеляризмов 1-го лица и без дублирования с пробелами.
 */
export function buildEmployerFitItems(audit: DeepAudit | null): EmployerFitItem[] {
  if (!audit) return [];
  const items: EmployerFitItem[] = [];
  const texts: string[] = [];

  if (audit.honest_fit?.length) {
    for (const raw of audit.honest_fit) {
      const text = humanizeHonestFitLine(raw);
      if (!text || text.length < 4 || isNearDuplicate(texts, text)) continue;
      texts.push(text);
      items.push({ text, kind: GAP_FIT_RE.test(text) ? "learn" : "match" });
    }
  }

  if (audit.must_have_gaps?.length) {
    const gapText = `Потребует погружения: ${audit.must_have_gaps.map((g) => cleanFitLine(g)).filter(Boolean).join(", ")}`;
    if (gapText.length > 24 && !isNearDuplicate(texts, gapText)) {
      texts.push(gapText);
      items.push({ text: gapText, kind: "learn" });
    }
  }

  if (audit.nice_to_have_gaps?.length) {
    const plusText = `Новые инструменты (будут плюсом): ${audit.nice_to_have_gaps.map((g) => cleanFitLine(g)).filter(Boolean).join(", ")}`;
    if (plusText.length > 34 && !isNearDuplicate(texts, plusText)) {
      texts.push(plusText);
      items.push({ text: plusText, kind: "learn" });
    }
  }

  return items;
}

export interface DescriptionBlock {
  type: "heading" | "paragraph" | "list";
  text?: string;
  items?: string[];
}

const HEADING_RE =
  /^(ключевые задачи|задачи|обязанности|что предстоит делать|чем предстоит заниматься|требования|что мы жд[её]м|наши ожидания|ожидания|будет плюсом|условия|мы предлагаем|что мы предлагаем|стек|технологии|о компании|о проекте|о команде|формат работы|этапы отбора)\s*:?\s*$/i;

export function formatDescriptionBlocks(raw: string | undefined): DescriptionBlock[] {
  const src = String(raw || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/[\u2013\u2014]/g, "-")
    .trim();
  if (!src) return [];

  const blocks: DescriptionBlock[] = [];
  const rawLines = src.split("\n");
  let currentList: string[] = [];

  const flushList = () => {
    if (currentList.length > 0) {
      blocks.push({ type: "list", items: [...currentList] });
      currentList = [];
    }
  };

  for (const lineRaw of rawLines) {
    const line = lineRaw.replace(/\s+/g, " ").trim();
    if (!line) {
      flushList();
      continue;
    }

    if (HEADING_RE.test(line) || (line.length <= 54 && line.endsWith(":") && !/^[-•*]/.test(line))) {
      flushList();
      blocks.push({ type: "heading", text: line.replace(/:$/, "") });
      continue;
    }

    if (/^([•\-*]|\d+[.)])\s+/.test(line)) {
      const cleaned = line.replace(/^([•\-*]|\d+[.)])\s+/, "").trim();
      if (cleaned) currentList.push(cleaned);
      continue;
    }

    flushList();
    blocks.push({ type: "paragraph", text: line });
  }
  flushList();

  return blocks;
}

const SUMMARY_NOISE_RE =
  /\?|откликайт|жд[её]м ваш|присылайт|пришлите|напишите в сопроводительн|укажите в отклике|начните отклик|если вы дочитали|будем рады знакомству/i;

export function extractSummaryBullets(
  vac: VacancyItem,
  audit: DeepAudit | null,
): { intro: string; bullets: string[]; extraNote: string } {
  const intro = cleanFitLine(audit?.tldr || vac.summary || "");
  const extraNote = cleanFitLine(audit?.reality_check || "");

  const bullets: string[] = [];
  const blocks = formatDescriptionBlocks(vac.description);
  for (const b of blocks) {
    if (b.type === "list" && b.items) {
      for (const item of b.items) {
        const cleaned = cleanFitLine(item);
        if (cleaned.length >= 12 && !SUMMARY_NOISE_RE.test(cleaned) && !isNearDuplicate(bullets, cleaned)) {
          bullets.push(capitalizeFirst(cleaned));
        }
        if (bullets.length >= 7) break;
      }
    }
    if (bullets.length >= 7) break;
  }

  // Если в описании не было явных списков, берём короткие информативные предложения (без вопросов)
  if (bullets.length < 3 && vac.description) {
    const sentences = String(vac.description)
      .replace(/\s+/g, " ")
      .split(/(?<=[.!?])\s+/)
      .map((s) => cleanFitLine(s))
      .filter((s) => s.length >= 25 && s.length <= 220 && !SUMMARY_NOISE_RE.test(s));
    for (const sent of sentences) {
      if (!isNearDuplicate(bullets, sent) && (!intro || !isNearDuplicate([intro], sent))) {
        bullets.push(capitalizeFirst(sent));
      }
      if (bullets.length >= 6) break;
    }
  }

  return { intro, bullets, extraNote };
}

export function buildVacancyMarkdownForAi(
  vac: VacancyItem,
  savedAudit: DeepAudit | null,
  liveLetter: string,
): string {
  const lines: string[] = [];
  const title = String(vac.title || "Без названия").trim();
  lines.push(`# ${title}`);

  const meta: string[] = [];
  const company = String(vac.company || "").trim();
  if (company && company !== "Не указана") meta.push(`- **Компания:** ${company}`);
  if (typeof vac.score === "number" && !Number.isNaN(vac.score)) {
    meta.push(`- **Балл:** ${vac.score}/100`);
  }
  if (vac.source) meta.push(`- **Площадка:** ${formatSourceLabel(vac.source)}`);
  const location = String(vac.location || "").trim();
  if (location && location !== "Не указан") meta.push(`- **Формат работы / локация:** ${location}`);
  const salary = cleanDisplaySalary(vac.salary);
  if (salary) meta.push(`- **Зарплата:** ${salary}`);
  const fresh = formatRelativeFreshness(vac);
  if (fresh.text) {
    const detail = fresh.title && fresh.title !== fresh.text ? ` (${fresh.title})` : "";
    meta.push(`- **Свежесть:** ${fresh.text}${detail}`);
  }
  if (vac.url) meta.push(`- **Ссылка:** ${vac.url}`);
  if (vac.contacts) meta.push(`- **Контакты:** ${vac.contacts}`);
  if (Boolean(vac.has_test)) {
    meta.push("- **Анкета при отклике:** Да (требуется заполнить форму на площадке)");
  }
  if (meta.length) lines.push("", meta.join("\n"));

  const fit = buildFitSummary(vac, savedAudit);
  if (fit.checklist.length) {
    lines.push("", "## Чек-лист отклика");
    for (const item of fit.checklist) lines.push(`- ${item}`);
  }

  const auditParts: string[] = [];
  const vLabel = getVerdictLabel(savedAudit?.verdict || vac.audit_verdict, savedAudit?.verdict_label);
  if (vLabel) auditParts.push(`- **Вердикт:** ${vLabel.text}`);
  if (savedAudit?.tldr) auditParts.push(`- **Коротко:** ${savedAudit.tldr}`);

  const emp = savedAudit?.employer_info;
  if (emp) {
    const empFacts: string[] = [];
    if (emp.trusted === true) empFacts.push("проверенный работодатель");
    else if (emp.trusted === false) empFacts.push("без галочки верификации");
    if (emp.accredited_it === true) empFacts.push("ИТ-аккредитация");
    if (typeof emp.open_vacancies === "number") empFacts.push(`открытых вакансий: ${emp.open_vacancies}`);
    if (emp.area) empFacts.push(`локация: ${emp.area}`);
    if (emp.industries?.length) empFacts.push(`сфера: ${emp.industries.slice(0, 3).join(", ")}`);
    if (emp.site_url) empFacts.push(`сайт: ${emp.site_url}`);
    if (empFacts.length) auditParts.push(`- **Карточка компании:** ${empFacts.join("; ")}`);
  }

  if (savedAudit?.employer_summary) auditParts.push(`- **О работодателе:** ${savedAudit.employer_summary}`);
  if (savedAudit?.reality_check) auditParts.push(`- **Суть роли и условия:** ${savedAudit.reality_check}`);

  const sb = savedAudit?.score_breakdown;
  if (sb) {
    const bd: string[] = [];
    if (sb.stack_tasks !== undefined) bd.push(`стек и задачи ${sb.stack_tasks}/25`);
    if (sb.experience_level !== undefined) bd.push(`опыт ${sb.experience_level}/25`);
    if (sb.conditions_fit !== undefined) bd.push(`условия ${sb.conditions_fit}/25`);
    if (sb.company_clarity !== undefined) bd.push(`ясность компании ${sb.company_clarity}/25`);
    if (bd.length) auditParts.push(`- **Разбор балла:** ${bd.join(", ")}`);
  }

  if (fit.pros.length) {
    auditParts.push("", "### Плюсы");
    for (const p of fit.pros) auditParts.push(`- ${p}`);
  }

  if (fit.cautions.length) {
    auditParts.push("", "### Риски и нюансы");
    for (const r of fit.cautions) auditParts.push(`- ${r}`);
  }

  if (savedAudit?.must_have_gaps?.length || savedAudit?.nice_to_have_gaps?.length) {
    auditParts.push("", "### Пробелы по требованиям");
    if (savedAudit.must_have_gaps?.length) {
      auditParts.push(`- **Обязательные:** ${savedAudit.must_have_gaps.join(", ")}`);
    }
    if (savedAudit.nice_to_have_gaps?.length) {
      auditParts.push(`- **Будет плюсом:** ${savedAudit.nice_to_have_gaps.join(", ")}`);
    }
  }

  if (savedAudit?.honest_fit?.length) {
    auditParts.push("", "### Честная сверка с профилем");
    for (const h of savedAudit.honest_fit) auditParts.push(`- ${h}`);
  }

  if (savedAudit?.questions_for_hr?.length) {
    auditParts.push("", "### Вопросы для HR");
    savedAudit.questions_for_hr.forEach((q, idx) => auditParts.push(`${idx + 1}. ${q}`));
  }

  if (auditParts.length) {
    lines.push("", "## Аудит и разбор", ...auditParts);
  }

  const cleanLetter = String(liveLetter || "").trim();
  if (cleanLetter) {
    lines.push("", "## Текущий черновик письма", "", cleanLetter);
  }

  const fullDesc = String(vac.description || "").trim();
  if (fullDesc) {
    lines.push("", "## Полный текст описания вакансии", "", fullDesc);
  }

  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback ниже
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
