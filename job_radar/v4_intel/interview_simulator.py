"""Интерактивный симулятор собеседований и помощник по переписке с HR (v4.3.0)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from pydantic import BaseModel, Field, field_validator

from job_radar.llm.letter_guard import fix_gender_mode_in_letter
from job_radar.v4_intel.resume_tailor import (
    build_honesty_guard_context,
    call_router_structured,
    contains_deception_advice,
    extract_canonical_skills,
    extract_profile_facts,
    extract_profile_skill_sets,
    sanitize_dashes,
    sanitize_dashes_deep,
    to_plain_dict,
    violates_honesty,
)

__all__ = [
    "generate_interview_question",
    "evaluate_interview_answer",
    "suggest_hr_replies",
]

_VALID_MODES: tuple[str, ...] = ("warmup", "hr", "tech", "tricky")
_VALID_GENDERS: tuple[str, ...] = ("auto", "female", "male", "neutral")
_VALID_TONES: tuple[str, ...] = ("short", "confident", "clarify")

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
_WS_RE = re.compile(r"[ \t]{2,}")
_TOKEN_RE = re.compile(r"[a-zа-яё0-9+#]{3,}")
_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:%|раз|дн|час|мес|год|лет|тыс|млн|k|ms|sec|min|days?|hours?|months?|years?)?\b", re.IGNORECASE)

_CLICHE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"стрессоустойчив\w*", re.IGNORECASE),
    re.compile(r"командн\w+\s+игрок\w*", re.IGNORECASE),
    re.compile(r"быстр\w+\s+обуча\w*", re.IGNORECASE),
    re.compile(r"легк\w+\s+нахожу\s+общ\w+\s+язык", re.IGNORECASE),
    re.compile(r"нацелен\w*\s+на\s+результат", re.IGNORECASE),
    re.compile(r"fast\s+learner", re.IGNORECASE),
    re.compile(r"team\s+player", re.IGNORECASE),
    re.compile(r"detail[\s-]oriented", re.IGNORECASE),
)

_ACTION_VERB_RE = re.compile(
    r"\b(?:настроил[аи]?|собрал[аи]?|запустил[аи]?|автоматизировал[аи]?|ускорил[аи]?|"
    r"сократил[аи]?|выявил[аи]?|исправил[аи]?|внедрил[аи]?|оптимизировал[аи]?|проверил[аи]?|"
    r"договорил\w+|провел[аи]?|разобрал[аи]?|снизил[аи]?|построил[аи]?|написал[аи]?|"
    r"built|launched|automated|reduced|improved|fixed|shipped|designed|tested|migrated|debugged)\b",
    re.IGNORECASE,
)

# Дополнительные пары родовых форм для коротких HR-ответов (помимо letter_guard)
_EXTRA_GENDER_PAIRS_M_TO_F: tuple[tuple[str, str], ...] = (
    ("заинтересован", "заинтересована"),
    ("ознакомился", "ознакомилась"),
    ("посмотрел", "посмотрела"),
    ("прочитал", "прочитала"),
    ("изучил", "изучила"),
    ("увидел", "увидела"),
    ("готов", "готова"),
    ("согласен", "согласна"),
    ("уверен", "уверена"),
    ("выполнил", "выполнила"),
    ("сделал", "сделала"),
    ("направил", "направила"),
    ("приложил", "приложила"),
    ("отправил", "отправила"),
    ("написал", "написала"),
    ("учел", "учла"),
    ("учёл", "учла"),
    ("хотел бы", "хотела бы"),
    ("мог бы", "могла бы"),
    ("буду рад", "буду рада"),
    ("рад познакомиться", "рада познакомиться"),
    ("рад обсудить", "рада обсудить"),
    ("рад продолжить", "рада продолжить"),
    ("рад вернуться", "рада вернуться"),
)

_MALE_TO_FEMALE_EXTRA_RE: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"(?<![а-яё]){re.escape(m)}(?![а-яё])", re.IGNORECASE), f)
    for m, f in _EXTRA_GENDER_PAIRS_M_TO_F
]
_FEMALE_TO_MALE_EXTRA_RE: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"(?<![а-яё]){re.escape(f)}(?![а-яё])", re.IGNORECASE), m)
    for m, f in _EXTRA_GENDER_PAIRS_M_TO_F
]


class _SimQuestionSchema(BaseModel):
    question: str = ""
    what_they_check: str = ""
    hint: str = ""

    @field_validator("question", "what_they_check", "hint", mode="before")
    @classmethod
    def _coerce_str(cls, v: Any) -> str:
        return str(v or "").strip()


class _SimEvalSchema(BaseModel):
    score_10: int = 5
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    improved_answer: str = ""
    next_tip: str = ""

    @field_validator("score_10", mode="before")
    @classmethod
    def _coerce_score(cls, v: Any) -> int:
        try:
            num = int(round(float(v)))
        except (TypeError, ValueError):
            num = 5
        return max(1, min(10, num))

    @field_validator("strengths", "gaps", mode="before")
    @classmethod
    def _coerce_list(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x or "").strip()]
        if isinstance(v, str):
            return [ln.strip(" -*\t") for ln in v.splitlines() if ln.strip(" -*\t")]
        return []

    @field_validator("improved_answer", "next_tip", mode="before")
    @classmethod
    def _coerce_text(cls, v: Any) -> str:
        return str(v or "").strip()


class _HrReplyItemSchema(BaseModel):
    tone: str = "short"
    label: str = ""
    text: str = ""

    @field_validator("tone", "label", "text", mode="before")
    @classmethod
    def _coerce_item_str(cls, v: Any) -> str:
        return str(v or "").strip()


class _HrReplySchema(BaseModel):
    detected_topic: str = "general"
    red_flags: list[str] = Field(default_factory=list)
    replies: list[_HrReplyItemSchema] = Field(default_factory=list)

    @field_validator("detected_topic", mode="before")
    @classmethod
    def _coerce_topic(cls, v: Any) -> str:
        return str(v or "general").strip()

    @field_validator("red_flags", mode="before")
    @classmethod
    def _coerce_flags(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x or "").strip()]
        if isinstance(v, str):
            return [ln.strip(" -*\t") for ln in v.splitlines() if ln.strip(" -*\t")]
        return []


def _clean_str(val: Any) -> str:
    txt = str(val or "")
    if not txt:
        return ""
    txt = _EMOJI_RE.sub("", txt)
    txt = sanitize_dashes(txt)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in txt.splitlines()]
    cleaned = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def _clean_deep(obj: Any) -> Any:
    if isinstance(obj, str):
        return _clean_str(obj)
    if isinstance(obj, list):
        return [_clean_deep(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _clean_deep(v) for k, v in obj.items()}
    return sanitize_dashes_deep(obj)


def _preserve_case(orig: str, repl: str) -> str:
    if not orig:
        return repl
    if orig.isupper():
        return repl.upper()
    if orig[0].isupper():
        return repl[0].upper() + repl[1:]
    return repl


def _resolve_gender_and_lang(
    profile: Any,
    *,
    gender_mode: str | None = None,
    target_language: str | None = None,
) -> tuple[str, str]:
    p = to_plain_dict(profile)
    raw_gm = gender_mode if gender_mode is not None else p.get("gender_mode")
    gm = str(raw_gm or "auto").strip().lower()
    if gm not in _VALID_GENDERS:
        gm = "auto"

    raw_tl = target_language if target_language is not None else (p.get("target_language") or p.get("language"))
    tl = str(raw_tl or "ru").strip().lower()
    lang = "en" if tl == "en" else "ru"
    return gm, lang


def _apply_gender_mode(text: str, gender_mode: str, target_language: str) -> str:
    if not text or target_language == "en" or gender_mode == "auto":
        return text

    out = text
    fake_profile = SimpleNamespace(
        gender_mode=gender_mode,
        target_language=target_language,
        language=target_language,
    )
    try:
        out, _ = fix_gender_mode_in_letter(out, fake_profile)
    except Exception:
        pass

    if gender_mode == "female":
        for pat, repl in _MALE_TO_FEMALE_EXTRA_RE:
            out = pat.sub(lambda m, r=repl: _preserve_case(m.group(0), r), out)
    elif gender_mode == "male":
        for pat, repl in _FEMALE_TO_MALE_EXTRA_RE:
            out = pat.sub(lambda m, r=repl: _preserve_case(m.group(0), r), out)

    return out


def _g(gender_mode: str, male: str, female: str, neutral: str) -> str:
    if gender_mode == "female":
        return female
    if gender_mode == "male":
        return male
    return neutral


def _normalize_mode(mode: str | None) -> str:
    m = str(mode or "hr").strip().lower()
    return m if m in _VALID_MODES else "hr"


def _extract_vacancy_ctx(vacancy: Any) -> dict[str, Any]:
    v = to_plain_dict(vacancy)
    description = _clean_str(v.get("description") or "")
    has_test = bool(v.get("has_test")) or bool(
        re.search(
            r"(?:тестов\w*\s+задан\w*|live[\s\-]?cod\w*|лайвкод\w*|coding\s+challenge|take[\s\-]?home)",
            description,
            re.IGNORECASE,
        )
    )
    mentions_en = bool(
        re.search(
            r"(?:\benglish\b|\bанглийск\w*|\b[bc][12]\b|\bupper[\s\-]?intermediate\b|\bfluent\b)",
            f"{v.get('title') or ''} {description}",
            re.IGNORECASE,
        )
    )
    return {
        "title": _clean_str(v.get("title") or "") or "целевая роль",
        "company": _clean_str(v.get("company") or "") or "компания",
        "salary": _clean_str(v.get("salary") or ""),
        "location": _clean_str(v.get("location") or ""),
        "summary": _clean_str(v.get("summary") or ""),
        "pros": _clean_str(v.get("pros") or ""),
        "cons": _clean_str(v.get("cons") or ""),
        "red_flags": _clean_str(v.get("red_flags") or ""),
        "ats_gaps": _clean_str(v.get("ats_gaps") or ""),
        "description": description,
        "has_test": has_test,
        "mentions_en": mentions_en,
    }


def _extract_history_questions(history: Any) -> tuple[list[str], set[str]]:
    questions: list[str] = []
    qids: set[str] = set()
    if not history:
        return questions, qids
    items = history if isinstance(history, list) else [history]
    for item in items:
        if isinstance(item, str):
            q = _clean_str(item)
            if q:
                questions.append(q)
        elif isinstance(item, Mapping):
            q = _clean_str(item.get("question") or item.get("text") or "")
            if q:
                questions.append(q)
            qid = str(item.get("question_id") or "").strip()
            if qid:
                qids.add(qid)
    return questions, qids


def _normalize_question_key(q: str) -> str:
    low = q.lower().replace("ё", "е")
    low = re.sub(r"[^a-zа-я0-9\s]", " ", low)
    return re.sub(r"\s+", " ", low).strip()


def _question_tokens(q: str) -> set[str]:
    norm = _normalize_question_key(q)
    return {t for t in _TOKEN_RE.findall(norm) if len(t) >= 3}


def _is_duplicate_question(candidate: str, history_questions: list[str]) -> bool:
    cand_key = _normalize_question_key(candidate)
    if not cand_key:
        return True
    cand_toks = _question_tokens(candidate)
    for hq in history_questions:
        h_key = _normalize_question_key(hq)
        if not h_key:
            continue
        if cand_key == h_key:
            return True
        if cand_toks:
            h_toks = _question_tokens(hq)
            if h_toks:
                inter = len(cand_toks & h_toks)
                union = len(cand_toks | h_toks)
                if union > 0 and (inter / union) >= 0.78:
                    return True
    return False


def _make_question_id(mode: str, question: str) -> str:
    digest = hashlib.sha1(question.lower().encode("utf-8")).hexdigest()[:10]
    return f"q_{mode}_{digest}"


def _short_clause(raw: str, max_len: int = 90) -> str:
    if not raw:
        return ""
    first = re.split(r"[\n;]+", raw)[0].strip(" -*.")
    return first[:max_len].strip()


def _analyze_skill_alignment(vc: dict[str, Any], pf: dict[str, Any]) -> dict[str, list[str]]:
    vac_blob = f"{vc['title']} {vc['description'][:2500]} {vc['pros']} {vc['cons']} {vc['ats_gaps']}"
    vac_skills = sorted(extract_canonical_skills(vac_blob))
    hands_on_set, other_pos_set, hard_no_set = extract_profile_skill_sets(pf)
    ai_set = extract_canonical_skills("\n".join(pf["ai_assisted_stack"])) - hard_no_set

    matched_hands_on = [s for s in vac_skills if s in hands_on_set]
    matched_ai = [s for s in vac_skills if s in ai_set and s not in hands_on_set]
    matched_other = [s for s in vac_skills if s in other_pos_set and s not in hands_on_set and s not in ai_set]
    gap_skills = [
        s for s in vac_skills if s not in hands_on_set and s not in ai_set and s not in other_pos_set
    ]
    hard_no_hits = [s for s in vac_skills if s in hard_no_set]

    return {
        "vac_skills": vac_skills,
        "matched_hands_on": matched_hands_on,
        "matched_ai": matched_ai,
        "matched_other": matched_other,
        "gap_skills": gap_skills,
        "hard_no_hits": hard_no_hits,
    }


def _build_question_pool(
    mode: str,
    vc: dict[str, Any],
    pf: dict[str, Any],
    align: dict[str, list[str]],
    lang: str,
) -> list[dict[str, str]]:
    title = vc["title"]
    company = vc["company"]
    strong = align["matched_hands_on"] + align["matched_other"]
    lead_strong = ", ".join(strong[:3]) if strong else (pf["role"] or title)
    ai_focus = ", ".join(align["matched_ai"][:2])
    gap_focus = (
        ", ".join(align["gap_skills"][:2])
        or _short_clause(vc["cons"], 60)
        or _short_clause(vc["ats_gaps"], 60)
    )
    hard_no_focus = ", ".join(align["hard_no_hits"][:2])
    case_hint = _short_clause(pf["cases"][0], 110) if pf["cases"] else ""
    salary_hint = pf["salary_expectation"] or vc["salary"]

    if lang == "en":
        if mode == "warmup":
            return [
                {
                    "question": "To warm up: in your own words, which project or task from your resume feels most natural to talk about first?",
                    "what_they_check": "Ease of storytelling and clear personal contribution without pressure.",
                    "hint": (
                        f"Pick one concrete example around {lead_strong}. Just describe the context, what you did, and what came out of it."
                        + (f" Good anchor: {case_hint}." if case_hint else "")
                    ),
                },
                {
                    "question": f"What part of your day-to-day work around {lead_strong} do you genuinely enjoy doing the most?",
                    "what_they_check": "Natural motivation and alignment with the core routine of the role.",
                    "hint": "Talk plainly about the type of tasks that give you focus and feel useful, without buzzwords.",
                },
                {
                    "question": "If we looked at your recent work together, which result would make you quietly proud?",
                    "what_they_check": "Real ownership and awareness of practical value delivered.",
                    "hint": "One calm sentence about what changed because of your work is plenty." + (f" For example: {case_hint}." if case_hint else ""),
                },
                {
                    "question": f"When starting a familiar task for a {title}-like goal, what is usually your comfortable first step?",
                    "what_they_check": "Clear, calm work rhythm and practical habits.",
                    "hint": "Explain it the way you would tell a future teammate on a casual intro call.",
                },
                {
                    "question": "What kind of collaboration or team pace helps you do your calmest, best work?",
                    "what_they_check": "Working style fit and honest expectations about communication.",
                    "hint": "Mention concrete things: clear written briefs, async updates, or short focused syncs.",
                },
                {
                    "question": f"What made you curious enough to open and consider the {title} role at {company}?",
                    "what_they_check": "Honest initial interest without rehearsed flattery.",
                    "hint": "Share one simple detail from the posting that felt close to your real experience.",
                },
            ]

        if mode == "hr":
            return [
                {
                    "question": f"What caught your attention about the {title} role at {company} specifically?",
                    "what_they_check": "Whether your motivation matches the real scope of the role instead of mass applying.",
                    "hint": "Name 1-2 specific tasks from the posting and connect them to work you have actually done.",
                },
                {
                    "question": "Walk me through the experience that best prepares you for this position.",
                    "what_they_check": "Clarity, relevance, and ability to explain outcomes without fluff.",
                    "hint": f"Use one concrete example around {lead_strong}: context, your action, and measurable result.",
                },
                {
                    "question": "What are your compensation expectations and when could you start?",
                    "what_they_check": "Budget fit, transparency, and practical readiness.",
                    "hint": (
                        f"Anchor around your real range ({salary_hint}) and state clearly whether it is net/gross and negotiable."
                        if salary_hint
                        else "Give a realistic range and ask about the budgeted band and review cadence."
                    ),
                },
                {
                    "question": "Why are you considering a change right now, and what kind of team works best for you?",
                    "what_they_check": "Decision maturity, tone toward past employers, and team culture alignment.",
                    "hint": "Keep it factual and forward-looking without blaming previous teams.",
                },
                {
                    "question": "What work format, schedule, and communication rhythm help you do your best work?",
                    "what_they_check": "Remote discipline, timezone overlap, and async communication habits.",
                    "hint": "Mention concrete habits: clear written updates, async check-ins, and predictable availability.",
                },
                {
                    "question": "How do you usually align priorities with a manager when several urgent tasks arrive together?",
                    "what_they_check": "Ownership, conflict avoidance risk, and structured communication.",
                    "hint": "Explain how you surface trade-offs early and propose an order of execution.",
                },
                {
                    "question": f"What would make the first 60 days as a {title} feel successful to you?",
                    "what_they_check": "Whether you think in outcomes and onboarding milestones.",
                    "hint": "Focus on learning the workflow fast, shipping 1-2 small wins, and clarifying acceptance criteria.",
                },
            ]

        if mode == "tech":
            pool = [
                {
                    "question": f"Describe a real task where you used {lead_strong}. What constraints did you face and what was the outcome?",
                    "what_they_check": "Hands-on depth, decision logic, and honesty about your exact contribution.",
                    "hint": "Structure as situation -> constraint -> action -> result." + (f" Case: {case_hint}." if case_hint else ""),
                },
                {
                    "question": "How do you debug an unexpected failure in a system or process you did not build yourself?",
                    "what_they_check": "Systematic troubleshooting instead of guessing.",
                    "hint": "Walk through reproducing the issue, checking logs and inputs, isolating one hypothesis, and verifying the fix.",
                },
                {
                    "question": f"Imagine you receive an ambiguous brief for a {title} task with a tight deadline. What are your first three steps?",
                    "what_they_check": "Requirements clarification, scoping, and risk management.",
                    "hint": "Mention confirming goals, cutting scope to a working core, and agreeing on a check-in point.",
                },
                {
                    "question": "How do you check the quality and edge cases of your work before handing it over?",
                    "what_they_check": "Discipline, attention to empty/invalid inputs, and handover clarity.",
                    "hint": "List concrete checks you actually run and note how you document limitations.",
                },
                {
                    "question": "Tell me about a time you had to choose between speed and reliability. How did you decide?",
                    "what_they_check": "Engineering judgment and ability to explain trade-offs.",
                    "hint": "Show why the chosen trade-off made sense for that deadline and what you followed up with later.",
                },
                {
                    "question": "What do you look for first when taking over an existing codebase, workflow, or dataset?",
                    "what_they_check": "Onboarding speed and pragmatic mindset.",
                    "hint": "Talk about mapping inputs/outputs, identifying fragile spots, and avoiding premature rewrites.",
                },
                {
                    "question": "How do you estimate a task when part of the requirements is still unknown?",
                    "what_they_check": "Realistic planning and early escalation.",
                    "hint": "Split into small deliverables, give a range instead of a single guess, and flag unknowns upfront.",
                },
            ]
            if ai_focus:
                pool.insert(
                    1,
                    {
                        "question": f"How do you work with {ai_focus} in practice, and how do you verify output when using AI tools?",
                        "what_they_check": "Honesty about AI assistance and ability to review and validate results.",
                        "hint": "State clearly what you delegate to AI and how you personally verify logic, edge cases, and security.",
                    },
                )
            return pool

        # tricky EN
        pool = []
        if gap_focus:
            pool.append(
                {
                    "question": f"The role mentions {gap_focus}, which does not stand out strongly in your profile. How would you handle that on day one?",
                    "what_they_check": "Honesty under pressure and concrete ramp-up plan.",
                    "hint": f"Acknowledge the gap in {gap_focus} directly, point to the closest related skill you have, and outline a realistic onboarding step.",
                }
            )
        if hard_no_focus:
            pool.append(
                {
                    "question": f"We sometimes need help with {hard_no_focus}. Can you take full ownership of that right away?",
                    "what_they_check": "Whether you overpromise or hold clear, honest boundaries.",
                    "hint": f"State plainly that {hard_no_focus} is outside your current hands-on scope and ask how critical it is in month one.",
                }
            )
        pool.extend(
            [
                {
                    "question": "Tell me about a task that went wrong because of your own mistake. What did you change afterward?",
                    "what_they_check": "Accountability and ability to learn without making excuses.",
                    "hint": "Own the mistake calmly, explain the root cause fix, and describe the safeguard you use now.",
                },
                {
                    "question": "Why should we pick you over a candidate who has more formal years in this exact title?",
                    "what_they_check": "Self-awareness, practical value, and grounded confidence.",
                    "hint": "Skip clichés. Point to one real deliverable or working habit that reduces onboarding risk.",
                },
                {
                    "question": "What is a piece of critical feedback you received recently that was hard to hear?",
                    "what_they_check": "Coachability and emotional stability.",
                    "hint": "Show that you separated tone from signal and turned it into a concrete adjustment.",
                },
                {
                    "question": "How would you respond if a stakeholder pushed back on your solution and asked for a shortcut you think is risky?",
                    "what_they_check": "Tact, clarity on risks, and business pragmatism.",
                    "hint": "Describe presenting options with clear trade-offs and letting the stakeholder decide with eyes open.",
                },
                {
                    "question": "When was the last time you admitted you did not know an answer during work, and what happened next?",
                    "what_they_check": "Intellectual honesty versus bluffing.",
                    "hint": "Show how quickly you framed the open question, investigated it, and came back with a verified answer.",
                },
            ]
        )
        return pool

    # Русский язык
    if mode == "warmup":
        return [
            {
                "question": "Давайте начнём спокойно: расскажите своими словами о проекте или задаче из вашего опыта, про которые проще всего говорить прямо сейчас.",
                "what_they_check": "Естественную подачу без заученного текста и понятный личный вклад.",
                "hint": (
                    f"Выберите один близкий пример по теме {lead_strong}: что было на входе, что сделали вы и что получилось."
                    + (f" Можно опереться на реальный кейс: {case_hint}." if case_hint else "")
                ),
            },
            {
                "question": f"Какая часть повседневной работы с {lead_strong} вам действительно нравится и даётся комфортнее всего?",
                "what_they_check": "Живую мотивацию и совпадение ваших рабочих предпочтений с задачами роли.",
                "hint": "Говорите просто, как на обычном знакомстве с командой: какие задачи вам интересно решать руками.",
            },
            {
                "question": "Если вспомнить недавний опыт, каким понятным результатом вы сами довольны больше всего?",
                "what_they_check": "Умение спокойно называть свою пользу через реальные факты.",
                "hint": "Не нужны громкие цифры: достаточно одного честного примера, где стало быстрее, проще или надёжнее."
                + (f" Опора из резюме: {case_hint}." if case_hint else ""),
            },
            {
                "question": f"Если представить похожую на «{title}» задачу в спокойном темпе, с какого первого шага вы обычно начинаете?",
                "what_they_check": "Понятную логику действий и привычный рабочий ритм.",
                "hint": "Расскажите, как уточняете цель, проверяете исходные данные и делаете первый рабочий шаг.",
            },
            {
                "question": "В каком формате общения с коллегами и руководителем вам комфортнее всего работать?",
                "what_they_check": "Самостоятельность и совпадение по ожиданиям от коммуникации.",
                "hint": "Укажите, что помогает вам работать спокойно: понятная постановка задачи, переписка по делу или короткие созвоны.",
            },
            {
                "question": f"Что именно в описании роли «{title}» в «{company}» показалось вам близким по задачам?",
                "what_they_check": "Искренний интерес к содержанию работы без шаблонных комплиментов.",
                "hint": "Назовите 1-2 детали из вакансии, которые правда перекликаются с вашим опытом.",
            },
        ]

    if mode == "hr":
        return [
            {
                "question": f"Чем вас привлекла именно роль «{title}» в компании «{company}»?",
                "what_they_check": "Осознанность отклика: читали ли вы вакансию и совпадают ли ваши задачи с их потребностью.",
                "hint": "Назовите 1-2 конкретные задачи из описания и свяжите их со своим реальным опытом без общих комплиментов компании.",
            },
            {
                "question": "Расскажите коротко, какой ваш прошлый опыт ближе всего к задачам этой позиции?",
                "what_they_check": "Умение структурированно подать опыт и выделить релевантное без лишней воды.",
                "hint": f"Опирайтесь на {lead_strong} и один конкретный пример: что было на входе, что сделали вы и какой вышел результат."
                + (f" Можно опереться на кейс: {case_hint}." if case_hint else ""),
            },
            {
                "question": "На какую зарплатную вилку вы ориентируетесь и когда готовы выйти?",
                "what_they_check": "Совпадение с бюджетом, прозрачность ожиданий и готовность к старту.",
                "hint": (
                    f"Озвучьте реальный ориентир ({salary_hint}), уточните формат (на руки или до вычета) и спросите про бюджет роли."
                    if salary_hint
                    else "Назовите понятный диапазон на руки и спокойно уточните бюджет, заложенный на позицию."
                ),
            },
            {
                "question": "Почему вы сейчас рассматриваете новые предложения и что для вас важно в команде?",
                "what_they_check": "Зрелость решений, отсутствие токсичности к прошлым работодателям и совпадение по культуре.",
                "hint": "Говорите про то, куда хотите расти, а не про обиды на прошлое место: коротко, спокойно и по фактам.",
            },
            {
                "question": "Какой формат работы, график и ритм коммуникации для вас наиболее комфортны?",
                "what_they_check": "Самоорганизацию на удалёнке, совпадение по часовому поясу и привычку к прозрачной связи.",
                "hint": "Укажите реальный часовой пояс, формат созвонов и привычку фиксировать статусы текстом.",
            },
            {
                "question": "Если одновременно приходят три срочные задачи от разных коллег, как вы расставляете приоритеты?",
                "what_they_check": "Умение управлять ожиданиями и вовремя говорить о рисках по срокам.",
                "hint": "Покажите схему: оценить влияние и дедлайн, согласовать порядок с руководителем и заранее предупредить остальных.",
            },
            {
                "question": f"Что для вас будет хорошим результатом за первые 60 дней на позиции «{title}»?",
                "what_they_check": "Мышление результатом и реалистичные ожидания от испытательного срока.",
                "hint": "Сфокусируйтесь на быстром входе в процессы, 1-2 закрытых задачах и понятной обратной связи от команды.",
            },
        ]

    if mode == "tech":
        pool = [
            {
                "question": f"Опишите реальную рабочую задачу, где вы применяли {lead_strong}. Какая была проблема и чем всё закончилось?",
                "what_they_check": "Практическую глубину, логику решений и реальный личный вклад.",
                "hint": "Держите структуру: задача, ограничения, ваши конкретные действия, проверяемый результат."
                + (f" Опора из профиля: {case_hint}." if case_hint else ""),
            },
            {
                "question": "Как вы разбираетесь с ошибкой или сбоем в незнакомом процессе, который строили не вы?",
                "what_they_check": "Системность диагностики вместо хаотичных правок наугад.",
                "hint": "Опишите шаги: воспроизведение проблемы, проверка логов и входных данных, изоляция одной гипотезы, проверка фикса.",
            },
            {
                "question": f"Допустим, по роли «{title}» пришло размытое ТЗ и короткий срок. Какими будут ваши первые три шага?",
                "what_they_check": "Умение уточнять требования, резать лишнее и фиксировать границы задачи.",
                "hint": "Скажите, какие вопросы зададите до старта, как выделите минимальный рабочий результат и когда покажете промежуточный итог.",
            },
            {
                "question": "Как вы проверяете качество своего результата и краевые случаи перед передачей задачи?",
                "what_they_check": "Инженерную аккуратность, работу с пустыми/битыми данными и понятную передачу работы.",
                "hint": "Назовите конкретные проверки, которые реально делаете: сверка с критериями, тест крайних входов, короткое описание запуска.",
            },
            {
                "question": "Вспомните ситуацию, где пришлось выбирать между скоростью и надёжностью. Как приняли решение?",
                "what_they_check": "Умение взвешивать компромиссы и объяснять последствия простым языком.",
                "hint": "Покажите, почему вариант подходил под конкретный срок и какой риск вы закрыли следующим шагом.",
            },
            {
                "question": "С чего вы начинаете аудит существующего процесса, скрипта или базы, если нужно быстро в них разобраться?",
                "what_they_check": "Скорость онбординга и отсутствие тяги всё переписывать с нуля без причины.",
                "hint": "Расскажите о карте входов/выходов, поиске узких мест и небольших безопасных улучшениях.",
            },
            {
                "question": "Как вы оцениваете сроки задачи, если часть деталей пока неизвестна?",
                "what_they_check": "Реалистичность планирования и привычку заранее поднимать блокеры.",
                "hint": "Объясните разбиение на этапы, оценку диапазоном и договорённость о контрольной точке.",
            },
        ]
        if ai_focus:
            pool.insert(
                1,
                {
                    "question": f"Насколько самостоятельно вы работаете с {ai_focus} и как проверяете результат, если подключаете ИИ-инструменты?",
                    "what_they_check": "Честность о роли ИИ и умение критически проверять итоговый код или текст.",
                    "hint": f"Прямо разделите, где {ai_focus} ускоряется с помощью ИИ, а как вы сами проверяете логику, краевые случаи и безопасность.",
                },
            )
        return pool

    # tricky RU
    pool = []
    if gap_focus:
        pool.append(
            {
                "question": f"В вакансии указано требование «{gap_focus}», а в вашем опыте оно почти не раскрыто. Как планируете закрывать этот пробел?",
                "what_they_check": "Честность под давлением и способность предложить конкретный план входа.",
                "hint": f"Не выдумывайте стаж: прямо подтвердите пробел по «{gap_focus}», назовите ближайший смежный навык и понятный шаг освоения.",
            }
        )
    if hard_no_focus:
        pool.append(
            {
                "question": f"У нас иногда нужно полностью вести направление «{hard_no_focus}». Возьмёте его на себя с первого месяца?",
                "what_they_check": "Готовность честно держать границы вместо пустых обещаний.",
                "hint": f"Спокойно скажите, что «{hard_no_focus}» вне вашего текущего практического профиля, и уточните долю этих задач в роли.",
            }
        )
    if vc["mentions_en"] and pf["en_is_non_fluent"]:
        pool.append(
            {
                "question": "На созвоне с зарубежными коллегами понадобится свободный английский. Насколько комфортно вы его потянете?",
                "what_they_check": "Реалистичность самооценки по языку без приукрашивания.",
                "hint": f"Назовите свой реальный уровень ({pf['en_level']}), отделите чтение документации и переписку от свободных устных созвонов.",
            }
        )
    pool.extend(
        [
            {
                "question": "Расскажите о задаче, которая пошла не по плану из-за вашей ошибки. Что вы изменили после этого?",
                "what_they_check": "Личную ответственность и умение делать выводы без поиска виноватых.",
                "hint": "Коротко опишите ошибку, как исправили последствия и какую проверку добавили в свою работу.",
            },
            {
                "question": "Почему нам стоит выбрать именно вас, если на позицию откликаются кандидаты с большим формальным стажем?",
                "what_they_check": "Трезвую самооценку и умение говорить через пользу без штампов.",
                "hint": "Не обещайте «быстро обучаюсь». Назовите 1-2 реальных результата или рабочих привычки, которые снизят риск для команды.",
            },
            {
                "question": "Какую жёсткую или неприятную обратную связь вы получали и как на неё отреагировали?",
                "what_they_check": "Способность принимать критику и переводить её в улучшение.",
                "hint": "Покажите, что отделили эмоции от сути замечания и сделали конкретное изменение.",
            },
            {
                "question": "Что вы сделаете, если руководитель просит срезать угол и сдать решение с риском, а вы видите проблему?",
                "what_they_check": "Баланс принципиальности, такта и бизнес-мышления.",
                "hint": "Расскажите, как выложите варианты с ценой риска и сроком, чтобы решение было осознанным.",
            },
            {
                "question": "Когда в последний раз на работе вы прямо сказали «я этого не знаю»? Как вы действовали дальше?",
                "what_they_check": "Честность против привычки блефовать.",
                "hint": "Опишите, как быстро уточнили рамки вопроса, проверили источники и вернулись с ответом.",
            },
        ]
    )
    return pool


def _pick_unique_question(
    mode: str,
    pool: list[dict[str, str]],
    history_questions: list[str],
    vc: dict[str, Any],
    lang: str,
) -> dict[str, str]:
    for item in pool:
        if not _is_duplicate_question(item["question"], history_questions):
            return item

    # Если базовый пул исчерпан, собираем уникальную вариацию с номером раунда
    round_num = len(history_questions) + 1
    title = vc["title"]
    company = vc["company"]
    if lang == "en":
        fallback_variants = {
            "warmup": f"Round {round_num}: pick one simple task from your recent work related to {title} and explain it as if talking to a friendly teammate.",
            "hr": f"Round {round_num}: if you join {company} as a {title}, what question would you want answered before signing an offer?",
            "tech": f"Round {round_num}: walk through a second practical scenario for {title} where input data is messy and you only have two hours.",
            "tricky": f"Round {round_num}: suppose your first month as a {title} is slower than expected. How would you diagnose why and talk to your manager?",
        }
        q = fallback_variants.get(mode, fallback_variants["hr"])
        return {
            "question": q,
            "what_they_check": "Depth of reflection and practical maturity across repeated scenarios.",
            "hint": "Answer concisely using one real habit from your past work.",
        }

    fallback_variants_ru = {
        "warmup": f"Раунд {round_num}: вспомните ещё одну спокойную рабочую задачу, близкую к «{title}», и коротко опишите, как вы довели её до результата.",
        "hr": f"Раунд {round_num}: какой главный вопрос к команде «{company}» вы бы прояснили перед тем, как принять оффер на роль «{title}»?",
        "tech": f"Раунд {round_num}: разберём ещё один сценарий для роли «{title}» - данные на входе неполные, а рабочий результат нужен через два часа. Как построите работу?",
        "tricky": f"Раунд {round_num}: представьте, что через месяц на позиции «{title}» темп ниже ожидаемого. Как разберёте причину и построите разговор с руководителем?",
    }
    q_ru = fallback_variants_ru.get(mode, fallback_variants_ru["hr"])
    return {
        "question": q_ru,
        "what_they_check": "Умение трезво оценивать рабочие риски и не повторять заготовленный ответ.",
        "hint": "Опирайтесь на реальные рабочие привычки: факты, критерии и понятный следующий шаг.",
    }


def generate_interview_question(
    vacancy: dict[str, Any] | None,
    profile: dict[str, Any] | Any = None,
    mode: str = "hr",
    history: list[Any] | None = None,
    llm_router: Any = None,
    *,
    gender_mode: str | None = None,
    target_language: str | None = None,
) -> dict[str, Any]:
    """Генерирует один практический вопрос для тренажёра собеседований без повторов по history."""
    norm_mode = _normalize_mode(mode)
    vc = _extract_vacancy_ctx(vacancy)
    pf = extract_profile_facts(profile)
    gm, lang = _resolve_gender_and_lang(profile, gender_mode=gender_mode, target_language=target_language)
    history_questions, _ = _extract_history_questions(history)
    align = _analyze_skill_alignment(vc, pf)
    pool = _build_question_pool(norm_mode, vc, pf, align, lang)
    fallback_item = _pick_unique_question(norm_mode, pool, history_questions, vc, lang)

    chosen = dict(fallback_item)

    if llm_router is not None:
        guard_ctx = build_honesty_guard_context(pf)
        mode_desc_ru = {
            "warmup": "мягкая поддерживающая разминка строго по реальным проектам и задачам из резюме кандидата без стресс-давления и каверз",
            "hr": "HR-скрининг (мотивация, релевантность опыта, зарплатная вилка, формат, команда)",
            "tech": "практический профильный вопрос по задачам и стеку вакансии",
            "tricky": "каверзный, но уважительный вопрос по пробелам, смене профиля, ошибкам или жёстким границам",
        }
        mode_desc_en = {
            "warmup": "calm, supportive warm-up question strictly grounded in the candidate's real resume projects with zero pressure",
            "hr": "HR screening (motivation, relevant experience, salary range, work format, team fit)",
            "tech": "practical role-specific question about real tasks and stack from the posting",
            "tricky": "tough yet respectful question about skill gaps, career pivot, mistakes, or clear boundaries",
        }
        history_block = "\n".join(f"- {q}" for q in history_questions[-12:]) or "- (пока нет)"
        excluded_block = ", ".join(pf["excluded_projects"][:6]) or "нет"

        if lang == "en":
            system_prompt = (
                "You are a calm, practical interviewer running a mock interview.\n"
                f"Generate ONE question in mode: {mode_desc_en[norm_mode]}.\n"
                "Rules:\n"
                "1. Output strictly in English.\n"
                "2. Do NOT repeat or paraphrase any question from history.\n"
                "3. Do NOT mention excluded_projects and do NOT encourage lying or faking experience.\n"
                "4. Do NOT use em/en dashes or emojis.\n"
                "Return strict JSON:\n"
                '{"question": "...", "what_they_check": "...", "hint": "..."}'
            )
        else:
            system_prompt = (
                "Ты спокойный и точный интервьюер на тренировочном собеседовании.\n"
                f"Сформулируй ОДИН вопрос в режиме: {mode_desc_ru[norm_mode]}.\n"
                "Строгие правила:\n"
                "1. Пиши строго на естественном русском языке без канцелярита.\n"
                "2. НЕ повторяй и НЕ перефразируй вопросы из списка уже заданных.\n"
                "3. НЕ упоминай проекты из excluded_projects и НЕ подталкивай к обману.\n"
                "4. НЕ используй длинные/средние тире и эмодзи (только обычный дефис '-' или ':').\n"
                "Верни строго JSON:\n"
                '{"question": "...", "what_they_check": "...", "hint": "..."}'
            )

        user_prompt = (
            f"ВАКАНСИЯ: {vc['title']} | {vc['company']} | {vc['salary'] or 'не указана'}\n"
            f"Описание: {vc['description'][:1400]}\n"
            f"Пробелы (cons/ats_gaps): {vc['cons'][:250]} {vc['ats_gaps'][:200]}\n"
            f"ПРОФИЛЬ: {pf['role'] or pf['name']}\n"
            f"Опыт руками: {'; '.join(pf['hands_on_experience'][:5]) or 'не указан'}\n"
            f"Стек с ИИ: {'; '.join(pf['ai_assisted_stack'][:4]) or 'нет'}\n"
            f"Hard-no: {'; '.join(pf['hard_no_claims'][:4]) or 'нет'}\n"
            f"Исключённые проекты: {excluded_block}\n"
            f"Настройки речи: gender_mode={gm}, target_language={lang}\n"
            f"УЖЕ ЗАДАННЫЕ ВОПРОСЫ:\n{history_block}"
        )

        parsed = call_router_structured(llm_router, system_prompt, user_prompt, _SimQuestionSchema)
        if isinstance(parsed, _SimQuestionSchema) and parsed.question.strip():
            q_cand = _clean_str(parsed.question)
            check_cand = _clean_str(parsed.what_they_check) or fallback_item["what_they_check"]
            hint_cand = _clean_str(parsed.hint) or fallback_item["hint"]
            if (
                not _is_duplicate_question(q_cand, history_questions)
                and not contains_deception_advice(q_cand)
                and not violates_honesty(hint_cand, **guard_ctx)
                and not any(ex in q_cand.lower() for ex in guard_ctx["excluded_low"])
            ):
                chosen = {
                    "question": q_cand,
                    "what_they_check": check_cand,
                    "hint": hint_cand,
                }

    final_q = _clean_str(chosen["question"])
    return _clean_deep(
        {
            "ok": True,
            "question_id": _make_question_id(norm_mode, final_q),
            "mode": norm_mode,
            "question": final_q,
            "what_they_check": _clean_str(chosen["what_they_check"]),
            "hint": _clean_str(chosen["hint"]),
        }
    )


def _evaluate_answer_fallback(
    vc: dict[str, Any],
    pf: dict[str, Any],
    question: str,
    user_answer: str,
    *,
    gm: str,
    lang: str,
) -> dict[str, Any]:
    ans = user_answer.strip()
    ans_len = len(ans)
    ans_low = ans.lower().replace("ё", "е")
    guard_ctx = build_honesty_guard_context(pf)

    align = _analyze_skill_alignment(vc, pf)
    relevant_skills = list(
        dict.fromkeys(align["matched_hands_on"] + align["matched_other"] + align["matched_ai"] + align["vac_skills"][:4])
    )
    mentioned_skills = [s for s in relevant_skills if s.lower() in ans_low]
    has_numbers = bool(_NUMBER_RE.search(ans))
    has_actions = bool(_ACTION_VERB_RE.search(ans))
    cliche_hits = [m.group(0) for pat in _CLICHE_PATTERNS for m in pat.finditer(ans)]
    honesty_issue = violates_honesty(ans, **guard_ctx)

    # Расчёт балла 1..10
    score = 5
    if ans_len < 30:
        score = 2
    elif ans_len < 75:
        score = 4
    elif ans_len <= 900:
        score = 6
    elif ans_len <= 1500:
        score = 5
    else:
        score = 4

    if has_numbers:
        score += 1
    if has_actions:
        score += 1
    if mentioned_skills:
        score += 1
    if ans_len >= 120 and ("итог" in ans_low or "результат" in ans_low or "удалось" in ans_low or "result" in ans_low or "outcome" in ans_low):
        score += 1
    if cliche_hits:
        score -= 1
    if honesty_issue:
        score -= 2

    score = max(1, min(10, score))

    strengths: list[str] = []
    gaps: list[str] = []

    if lang == "en":
        if ans_len >= 100 and ans_len <= 1000:
            strengths.append("Good answer length: enough context without losing focus.")
        if has_actions:
            strengths.append("Clear personal actions are visible in how you describe the work.")
        if has_numbers:
            strengths.append("Includes concrete numbers or timeframes that add credibility.")
        if mentioned_skills:
            strengths.append(f"Directly tied to relevant topics: {', '.join(mentioned_skills[:3])}.")
        if not strengths:
            strengths.append("Direct attempt to answer the question without dodging it.")

        if ans_len < 80:
            gaps.append("Too brief: add one real example with your exact action and outcome.")
        if not has_numbers:
            gaps.append("No measurable signal: add a timeframe, volume, or concrete before/after change.")
        if not has_actions:
            gaps.append("Replace general phrasing with verbs showing what you personally did.")
        if cliche_hits:
            gaps.append(f"Generic wording detected ({', '.join(cliche_hits[:2])}): replace with a fact.")
        if honesty_issue:
            gaps.append("Watch honesty boundaries: avoid claiming skills listed as hard_no_claims or restricted projects.")
        if not gaps:
            gaps.append("Trim any extra detail so the key outcome stands out in the first two sentences.")

        base_skill = ", ".join(mentioned_skills[:2] or align["matched_hands_on"][:2])
        case_line = f" For example: {_short_clause(pf['cases'][0], 140)}." if pf["cases"] else ""
        if base_skill:
            improved_answer = (
                f"In my previous work with {base_skill}, I focused on breaking the task down clearly, "
                f"confirming constraints upfront, and verifying edge cases before delivery.{case_line} "
                f"On the {vc['title']} role I would follow the same approach and flag any open gaps openly."
            )
        else:
            improved_answer = (
                f"In my experience closest to {vc['title']}, I start by clarifying the goal and input constraints, "
                f"execute the core step myself, and double-check the output before handing it over.{case_line} "
                "If a specific tool is new to me, I state that upfront and propose a realistic ramp-up step."
            )
        next_tip = (
            "Practice saying this answer aloud in 45-60 seconds, leading with the context and ending with the result."
        )
    else:
        if 100 <= ans_len <= 1000:
            strengths.append("Хороший объём ответа: хватает контекста и нет лишнего затягивания.")
        if has_actions:
            strengths.append("Видны ваши конкретные действия, а не общие рассуждения.")
        if has_numbers:
            strengths.append("Есть цифры или сроки: это сразу усиливает доверие к ответу.")
        if mentioned_skills:
            strengths.append(f"Ответ привязан к нужным темам роли: {', '.join(mentioned_skills[:3])}.")
        if not strengths:
            strengths.append("Вы ответили прямо по теме вопроса без увиливания.")

        if ans_len < 80:
            gaps.append("Слишком коротко: добавьте один реальный пример по схеме задача -> ваши действия -> результат.")
        if not has_numbers:
            gaps.append("Не хватает ориентира по масштабу: добавьте срок, объём или понятный эффект до/после.")
        if not has_actions:
            gaps.append("Больше глаголов личного действия: покажите, что именно сделали вы руками.")
        if cliche_hits:
            gaps.append(f"Есть общие штампы ({', '.join(cliche_hits[:2])}): лучше заменить их фактом из практики.")
        if honesty_issue:
            gaps.append("Проверьте честность формулировки: не упоминайте запрещённые навыки из hard_no_claims или закрытые проекты.")
        if ans_len > 1400:
            gaps.append("Ответ перегружен деталями: сократите вводную часть до 1-2 предложений.")
        if not gaps:
            gaps.append("Можно сделать акцент ещё точнее: вынесите главный результат в конец без лишних оговорок.")

        action_done = _g(gm, "разобрал", "разобрала", "разбираю")
        action_check = _g(gm, "проверил", "проверила", "проверяю")
        action_ready = _g(gm, "готов", "готова", "могу")
        base_skill = ", ".join(mentioned_skills[:2] or align["matched_hands_on"][:2])
        case_line = f" Из реального опыта: {_short_clause(pf['cases'][0], 140)}." if pf["cases"] else ""
        if base_skill:
            improved_answer = (
                f"В похожих задачах с {base_skill} я сначала {action_done} цель и ограничения, "
                f"затем закрываю основной сценарий и отдельно {action_check} краевые случаи перед сдачей."
                f"{case_line} Для роли «{vc['title']}» {action_ready} опираться на этот же подход и прямо "
                "обозначать границы опыта, если встретится незнакомый инструмент."
            )
        else:
            improved_answer = (
                f"В задачах, близких к «{vc['title']}», я сначала уточняю ожидаемый результат и входные данные, "
                f"выполняю рабочую часть по шагам и {action_check} итог на реальных примерах.{case_line} "
                "Если по какому-то требованию нет коммерческой практики, говорю об этом прямо и показываю смежный опыт."
            )
        next_tip = (
            "Попробуйте проговорить улучшенный вариант вслух за 45-60 секунд: "
            "так ответ прозвучит естественно и без заученности."
        )

    return {
        "ok": True,
        "score_10": int(score),
        "strengths": strengths[:3],
        "gaps": gaps[:3],
        "improved_answer": _apply_gender_mode(improved_answer, gm, lang),
        "next_tip": next_tip,
    }


def evaluate_interview_answer(
    vacancy: dict[str, Any] | None,
    profile: dict[str, Any] | Any,
    question: str,
    user_answer: str,
    llm_router: Any = None,
    *,
    mode: str | None = None,
    gender_mode: str | None = None,
    target_language: str | None = None,
) -> dict[str, Any]:
    """Честно разбирает ответ кандидата без выдумывания фейкового опыта."""
    q_clean = _clean_str(question)
    a_clean = _clean_str(user_answer)
    if not q_clean:
        raise ValueError("Поле question обязательно и не может быть пустым.")
    if not a_clean:
        raise ValueError("Введите ваш ответ перед разбором.")

    vc = _extract_vacancy_ctx(vacancy)
    pf = extract_profile_facts(profile)
    gm, lang = _resolve_gender_and_lang(profile, gender_mode=gender_mode, target_language=target_language)
    fallback = _evaluate_answer_fallback(vc, pf, q_clean, a_clean, gm=gm, lang=lang)

    if llm_router is None:
        return _clean_deep(fallback)

    guard_ctx = build_honesty_guard_context(pf)
    if lang == "en":
        system_prompt = (
            "You are a fair, direct interview coach reviewing a candidate's answer.\n"
            "Rules:\n"
            "1. Output strictly in English.\n"
            "2. NEVER invent fake commercial experience, metrics, companies, or skills not present in the answer or profile.\n"
            "3. Respect hands_on_experience vs ai_assisted_stack vs hard_no_claims and never mention excluded_projects.\n"
            "4. Keep tone calm, honest, and practical. No clichés, no em/en dashes, no emojis.\n"
            "Return strict JSON:\n"
            '{"score_10": 7, "strengths": ["..."], "gaps": ["..."], "improved_answer": "...", "next_tip": "..."}'
        )
    else:
        gender_hint = {
            "female": "Пиши improved_answer строго от женского лица (сделала, разобрала, готова).",
            "male": "Пиши improved_answer строго от мужского лица (сделал, разобрал, готов).",
            "neutral": "Пиши improved_answer нейтрально без родовых глаголов 1-го лица.",
            "auto": "Подбери естественную форму 1-го лица по контексту профиля и ответа.",
        }[gm]
        system_prompt = (
            "Ты честный, спокойный и практичный карьерный наставник. Разбери ответ кандидата.\n"
            "Строгие правила:\n"
            "1. Пиши строго на естественном русском языке без канцелярита и лести.\n"
            "2. ЗАПРЕЩЕНО выдумывать фейковый опыт, цифры, компании или навыки, которых нет в ответе или профиле.\n"
            "3. Учитывай hard_no_claims (не приписывать) и excluded_projects (не упоминать).\n"
            f"4. {gender_hint}\n"
            "5. НЕ используй длинные/средние тире и эмодзи.\n"
            "Верни строго JSON:\n"
            '{"score_10": 7, "strengths": ["..."], "gaps": ["..."], "improved_answer": "...", "next_tip": "..."}'
        )

    user_prompt = (
        f"ВАКАНСИЯ: {vc['title']} | {vc['company']}\n"
        f"РЕЖИМ: {_normalize_mode(mode) if mode else 'interview'}\n"
        f"ПРОФИЛЬ:\n"
        f"Роль: {pf['role'] or pf['name']}\n"
        f"Опыт руками: {'; '.join(pf['hands_on_experience'][:5]) or 'не указан'}\n"
        f"Стек с ИИ: {'; '.join(pf['ai_assisted_stack'][:4]) or 'нет'}\n"
        f"Hard-no: {'; '.join(pf['hard_no_claims'][:4]) or 'нет'}\n"
        f"Реальные кейсы: {'; '.join(pf['cases'][:3]) or 'нет'}\n"
        f"Закрытые проекты: {', '.join(pf['excluded_projects'][:6]) or 'нет'}\n\n"
        f"ВОПРОС ИНТЕРВЬЮЕРА:\n{q_clean}\n\n"
        f"ОТВЕТ КАНДИДАТА:\n{a_clean[:2500]}"
    )

    parsed = call_router_structured(llm_router, system_prompt, user_prompt, _SimEvalSchema)
    if not isinstance(parsed, _SimEvalSchema):
        return _clean_deep(fallback)

    def _is_safe(txt: str) -> bool:
        return bool(txt) and not contains_deception_advice(txt) and not violates_honesty(txt, **guard_ctx)

    strengths = [s for s in (_clean_str(x) for x in parsed.strengths) if _is_safe(s)][:3]
    gaps = [g for g in (_clean_str(x) for x in parsed.gaps) if _is_safe(g)][:3]
    improved_raw = _clean_str(parsed.improved_answer)
    improved = (
        _apply_gender_mode(improved_raw, gm, lang)
        if _is_safe(improved_raw)
        else fallback["improved_answer"]
    )
    next_tip_raw = _clean_str(parsed.next_tip)
    next_tip = next_tip_raw if _is_safe(next_tip_raw) else fallback["next_tip"]

    return _clean_deep(
        {
            "ok": True,
            "score_10": max(1, min(10, int(parsed.score_10))),
            "strengths": strengths or fallback["strengths"],
            "gaps": gaps or fallback["gaps"],
            "improved_answer": improved,
            "next_tip": next_tip,
        }
    )


def _detect_hr_topic(hr_message: str) -> str:
    low = hr_message.lower().replace("ё", "е")
    if re.search(r"\b(?:оффер|offer|готовы сделать предложение|принять предложение)\b", low):
        return "offer"
    if re.search(r"(?:отказ|не готовы продолжить|выбрали друг|unfortunately|decided to move forward with other|не подходим друг другу)", low):
        return "rejection"
    if re.search(r"(?:тестов\w*|задани\w*|test\s*task|take[\s-]home|лайвкод|live[\s-]cod)", low):
        return "test_task"
    if re.search(r"(?:зарплат|вилку|вилка|зп\b|ожидания по деньг|компенсац|бюджет|оплата|ставк|salary|compensation|rate)", low):
        return "salary_negotiation"
    if re.search(r"(?:созвон|интервью|встреч\w*|поговорить|удобно ли завтра|камера|zoom|meet|call|interview)", low):
        return "call_invite"
    if re.search(r"(?:скрининг|пара вопросов|расскажите о себе|анкет|скринер|quick questions)", low):
        return "screening"
    return "general"


def _detect_hr_red_flags(hr_message: str, lang: str) -> list[str]:
    low = hr_message.lower().replace("ё", "е")
    flags: list[str] = []

    def _add(ru_txt: str, en_txt: str) -> None:
        flags.append(en_txt if lang == "en" else ru_txt)

    if re.search(r"(?:бесплатн\w*|без\s+оплаты|неоплачиваем\w*).{0,35}(?:тестов\w*|задани\w*|проект\w*|недел\w*|стажировк\w*)", low) or re.search(
        r"(?:тестов\w*|задани\w*).{0,35}(?:2[\s-]*3\s*дн|3[\s-]*5\s*дн|полноценн\w+\s+проект|боев\w+\s+задач|8\s*час|несколько\s+дней|unpaid)",
        low,
    ):
        _add(
            "Похоже на объёмное или бесплатное тестовое задание: заранее уточните лимит времени (обычно 2-4 часа) или предложите оплачиваемый пилот.",
            "Looks like a heavy or unpaid test task: clarify the time cap (typically 2-4 hours) or suggest a paid pilot.",
        )

    if re.search(r"(?:вилку\s+не\s+(?:раскрываем|называем|даём|даем)|без\s+вилки|сначала\s+назовите\s+ваш|по\s+итогам\s+собеседования|salary\s+is\s+confidential|cannot\s+share\s+the\s+range)", low):
        _add(
            "Рекрутер не раскрывает зарплатную вилку: можно спокойно обозначить свой ориентир и уточнить, попадает ли он в бюджет роли.",
            "Recruiter avoids sharing the salary band: state your range calmly and confirm if it fits their budget.",
        )

    if re.search(r"(?:без\s+оформления|в\s+конверте|черную|серую|неоплачиваем\w+\s+пробн\w*|unpaid\s+trial)", low):
        _add(
            "Сигнал по оформлению или неоплачиваемому пробному периоду: зафиксируйте договор и оплату до начала работы.",
            "Risk around contract or unpaid trial: confirm formal terms and payment before starting work.",
        )

    if re.search(r"(?:предоплат|оплатить\s+обучение|купить\s+доступ|фото\s+паспорта|данные\s+карты|pay\s+for\s+training)", low):
        _add(
            "Критичный сигнал: запрос денег, платного обучения или документов до оффера недопустим.",
            "Critical flag: requests for money, paid training, or ID documents before an offer are unsafe.",
        )

    if re.search(r"(?:срочно\s+сегодня|ответ\s+до\s+вечера|только\s+сегодня|must\s+decide\s+today|urgent\s+deadline)", low):
        _add(
            "Есть давление по срокам ответа: спокойно возьмите разумную паузу, чтобы проверить условия.",
            "Time pressure detected: take a calm pause to review terms properly.",
        )

    if re.search(r"(?:обязательно\s+с\s+камерой|камеру\s+нельзя\s+выключать|без\s+камеры\s+не\s+рассматриваем)", low):
        _add(
            "Жёсткое требование по видеосвязи: если формат вам не подходит, лучше обозначить это заранее.",
            "Strict camera requirement noted: clarify early if another format works better for you.",
        )

    return flags


def _build_hr_fallback_replies(
    topic: str,
    vc: dict[str, Any],
    pf: dict[str, Any],
    user_goal: str,
    *,
    gm: str,
    lang: str,
) -> list[dict[str, str]]:
    company_part = f" в «{vc['company']}»" if vc["company"] != "компания" else ""
    goal_clean = user_goal.strip(" .")
    salary_ref = pf["salary_expectation"] or vc["salary"]

    if lang == "en":
        goal_suffix = f" Also, regarding my preference: {goal_clean}." if goal_clean else ""
        if topic == "salary_negotiation":
            sal = salary_ref or "a market range aligned with the scope"
            short_t = f"Hi! Thanks for reaching out. My target range is {sal}.{goal_suffix} Does that fit your budget for this role?"
            conf_t = (
                f"Hello! I reviewed the role details and I am interested in discussing it further. "
                f"Based on the scope, my expectation is {sal}.{goal_suffix} If we are aligned on the band, I am glad to move to the next step."
            )
            clar_t = (
                f"Hi! Thanks for the message. Before naming a final number, could you share the approved budget range "
                f"and employment format (net/gross, bonuses)?{goal_suffix}"
            )
        elif topic == "test_task":
            short_t = f"Hi! Thanks for sending the task. What is the expected time cap and submission format?{goal_suffix}"
            conf_t = (
                f"Hello! I am glad to show my practical approach, though I usually limit unpaid test tasks to 2-4 hours. "
                f"If this scope is larger, we could agree on a smaller slice or a paid pilot.{goal_suffix}"
            )
            clar_t = (
                f"Hi! Thanks for the details. Could you clarify whether this task is for evaluation only, "
                f"what criteria you look at, and how long review usually takes?{goal_suffix}"
            )
        elif topic == "call_invite":
            short_t = f"Hi! Thanks for the invite. I can speak tomorrow or the day after; please share two time slots.{goal_suffix}"
            conf_t = (
                f"Hello! Thanks for reaching out. I would be glad to talk briefly about the role and see if we are a good match. "
                f"Let me know a couple of convenient slots and the expected call length.{goal_suffix}"
            )
            clar_t = (
                f"Hi! Happy to schedule a call. Could you briefly share who will join, the main focus of the conversation, "
                f"and the target salary range beforehand?{goal_suffix}"
            )
        elif topic == "offer":
            short_t = f"Hi! Thank you for the offer. I need a day to review the written terms carefully and will get back to you.{goal_suffix}"
            conf_t = (
                f"Hello! Thank you for the offer and a clear process. Please send the full written summary "
                f"(compensation, probation terms, format, start date) so I can review everything and confirm.{goal_suffix}"
            )
            clar_t = (
                f"Hi! Appreciate the offer. Could you clarify probation criteria, review schedule, "
                f"and whether the listed compensation is net or gross?{goal_suffix}"
            )
        elif topic == "rejection":
            short_t = f"Thank you for letting me know and for your time. Best of luck with the search!{goal_suffix}"
            conf_t = (
                f"Thanks for the clear update. I appreciate the conversation and will be glad to stay in touch "
                f"if a closer role opens up later.{goal_suffix}"
            )
            clar_t = (
                f"Thank you for the update. If you have a moment, I would appreciate one short line of feedback "
                f"on what mattered most in the final choice.{goal_suffix}"
            )
        else:
            short_t = f"Hi! Thanks for reaching out. I reviewed the message and would like to clarify the next step.{goal_suffix}"
            conf_t = (
                f"Hello! Thank you for your message. I am interested in learning more about the role and tasks, "
                f"and happy to discuss details at a convenient time.{goal_suffix}"
            )
            clar_t = (
                f"Hi! Thanks for writing. Could you share the core tasks, work format, and budgeted salary range "
                f"so we can quickly check mutual fit?{goal_suffix}"
            )

        return [
            {"tone": "short", "label": "Short and direct", "text": short_t},
            {"tone": "confident", "label": "Confident and structured", "text": conf_t},
            {"tone": "clarify", "label": "With a clarifying question", "text": clar_t},
        ]

    # Русский язык с честным родом
    interested = _g(gm, "заинтересован", "заинтересована", "интересно обсудить")
    ready = _g(gm, "готов", "готова", "могу")
    glad = _g(gm, "буду рад", "буду рада", "с интересом готовлюсь")
    reviewed = _g(gm, "ознакомился", "ознакомилась", "посмотрел сообщение")
    goal_ru = f" Отдельно отмечу: {goal_clean}." if goal_clean else ""
    if goal_ru and goal_clean[0].islower():
        goal_ru = f" Отдельно уточню пожелание: {goal_clean}."

    if gm in ("neutral", "auto"):
        glad_tail = "С интересом продолжу диалог."
    else:
        glad_tail = f"{glad} продолжить диалог."

    if topic == "salary_negotiation":
        sal_ru = salary_ref or "ориентир по рынку с учётом объёма задач"
        if gm == "neutral" or gm == "auto":
            conf_intro = f"Добрый день! {reviewed.capitalize()} с деталями позиции{company_part}, задачами интересно заняться."
        else:
            conf_intro = f"Добрый день! Я {reviewed} с деталями позиции{company_part} и {interested} в продолжении."
        short_t = f"Добрый день! Мой ориентир по оплате: {sal_ru}.{goal_ru} Подскажите, попадает ли это в бюджет роли?"
        conf_t = f"{conf_intro} По объёму задач ориентируюсь на {sal_ru}.{goal_ru} Если вилки совпадают, {ready} перейти к следующему этапу."
        clar_t = f"Добрый день! Чтобы назвать точную цифру, подскажите, пожалуйста, заложенную вилку, формат оформления и есть ли бонусная часть.{goal_ru}"
    elif topic == "test_task":
        short_t = f"Добрый день! Спасибо за тестовое. Подскажите, какой ориентир по времени на выполнение и формат сдачи?{goal_ru}"
        conf_t = (
            f"Добрый день! {ready.capitalize()} показать подход на практике, но бесплатные тестовые обычно ограничиваю 2-4 часами. "
            f"Если объём больше, предлагаю сузить задачу или обсудить оплачиваемый пилот.{goal_ru}"
        )
        clar_t = (
            f"Добрый день! Спасибо за описание задания. Уточните, пожалуйста, на что будете смотреть при проверке, "
            f"не уходит ли оно в прод и в какой срок дадите обратную связь?{goal_ru}"
        )
    elif topic == "call_invite":
        short_t = f"Добрый день! Спасибо за приглашение. {ready.capitalize()} созвониться в ближайшие два дня, пришлите 2-3 удобных слота.{goal_ru}"
        conf_t = (
            f"Добрый день! Спасибо за сообщение{company_part}. {glad_tail} "
            f"Пришлите удобные варианты времени и ориентир по длительности разговора.{goal_ru}"
        )
        clar_t = (
            f"Добрый день! С удовольствием согласую время. Подскажите заранее, кто будет на встрече, "
            f"какой главный фокус разговора и какой бюджет заложен на роль?{goal_ru}"
        )
    elif topic == "offer":
        short_t = f"Добрый день! Спасибо за оффер. Мне нужен один рабочий день, чтобы спокойно изучить условия и вернуться с ответом.{goal_ru}"
        if gm == "female":
            conf_t = (
                f"Добрый день! Благодарю за предложение и понятный процесс{company_part}. "
                f"Пришлите, пожалуйста, письменный оффер с суммой, условиями испытательного срока и датой старта, чтобы я всё зафиксировала.{goal_ru}"
            )
        elif gm == "male":
            conf_t = (
                f"Добрый день! Благодарю за предложение и понятный процесс{company_part}. "
                f"Пришлите, пожалуйста, письменный оффер с суммой, условиями испытательного срока и датой старта, чтобы я всё зафиксировал.{goal_ru}"
            )
        else:
            conf_t = (
                f"Добрый день! Благодарю за предложение и понятный процесс{company_part}. "
                f"Пришлите, пожалуйста, письменный оффер с суммой, условиями испытательного срока и датой старта для финального подтверждения.{goal_ru}"
            )
        clar_t = (
            f"Добрый день! Спасибо за оффер. Уточните, пожалуйста, критерии прохождения испытательного срока, "
            f"сумма указана на руки или до вычета, и как устроен пересмотр оплаты?{goal_ru}"
        )
    elif topic == "rejection":
        short_t = f"Спасибо, что написали и уделили время. Успешного поиска кандидата!{goal_ru}"
        conf_t = (
            f"Благодарю за честный ответ и понятную обратную связь. "
            f"{glad_tail.replace('продолжить диалог', 'остаться на связи') if 'продолжить диалог' in glad_tail else 'Буду открыт к связи'} Если позже появится более близкая роль, пишите.{goal_ru}"
        )
        if gm == "female":
            conf_t = f"Благодарю за честный ответ и время. Буду рада остаться на связи, если позже появится более близкая роль.{goal_ru}"
        elif gm == "male":
            conf_t = f"Благодарю за честный ответ и время. Буду рад остаться на связи, если позже появится более близкая роль.{goal_ru}"
        clar_t = f"Спасибо за обновление статуса. Если найдётся минутка, подскажите в одной фразе, чего не хватило относительно финального выбора.{goal_ru}"
    else:
        if gm == "female":
            conf_t = f"Добрый день! Спасибо за сообщение{company_part}. Я ознакомилась с деталями и заинтересована узнать больше о задачах.{goal_ru} {ready.capitalize()} обсудить детали в удобном формате."
        elif gm == "male":
            conf_t = f"Добрый день! Спасибо за сообщение{company_part}. Я ознакомился с деталями и заинтересован узнать больше о задачах.{goal_ru} {ready.capitalize()} обсудить детали в удобном формате."
        else:
            conf_t = f"Добрый день! Спасибо за сообщение{company_part}. Интересно узнать подробнее о задачах и ожидаемом результате.{goal_ru} Можно обсудить детали текстом или на коротком созвоне."
        short_t = f"Добрый день! Спасибо за сообщение. {ready.capitalize()} обсудить позицию, уточните удобный следующий шаг.{goal_ru}"
        clar_t = f"Добрый день! Спасибо, что написали. Подскажите коротко ключевые задачи, формат работы и зарплатную вилку, чтобы сразу сверить ожидания.{goal_ru}"

    return [
        {"tone": "short", "label": "Коротко и по делу", "text": short_t},
        {"tone": "confident", "label": "Уверенно и структурно", "text": conf_t},
        {"tone": "clarify", "label": "С уточняющим вопросом", "text": clar_t},
    ]


def suggest_hr_replies(
    hr_message: Any = "",
    profile: dict[str, Any] | Any = None,
    vacancy: dict[str, Any] | None = None,
    user_goal: str = "",
    gender_mode: str | None = None,
    target_language: str | None = None,
    llm_router: Any = None,
) -> dict[str, Any]:
    """Подбирает 3 готовых ответа HR в нужном тоне и роде с мягкой проверкой красных флагов."""
    if isinstance(hr_message, Mapping):
        payload = hr_message
        hr_text = _clean_str(payload.get("hr_message") or "")
        profile = payload.get("profile") if profile is None else profile
        vacancy = payload.get("vacancy") if vacancy is None else vacancy
        user_goal = str(payload.get("user_goal") or user_goal or "")
        gender_mode = payload.get("gender_mode") if gender_mode is None else gender_mode
        target_language = payload.get("target_language") if target_language is None else target_language
        llm_router = payload.get("llm_router") if llm_router is None else llm_router
    else:
        hr_text = _clean_str(hr_message)

    if not hr_text:
        raise ValueError("Вставьте сообщение от HR или рекрутера.")

    vc = _extract_vacancy_ctx(vacancy)
    pf = extract_profile_facts(profile)
    gm, lang = _resolve_gender_and_lang(profile, gender_mode=gender_mode, target_language=target_language)
    goal_clean = _clean_str(user_goal)

    topic = _detect_hr_topic(hr_text)
    red_flags = _detect_hr_red_flags(hr_text, lang)
    fallback_replies = _build_hr_fallback_replies(topic, vc, pf, goal_clean, gm=gm, lang=lang)

    if llm_router is None:
        return _clean_deep(
            {
                "ok": True,
                "detected_topic": topic,
                "red_flags": red_flags,
                "replies": fallback_replies,
            }
        )

    guard_ctx = build_honesty_guard_context(pf)
    if lang == "en":
        system_prompt = (
            "You help a candidate write calm, natural, human replies to a recruiter.\n"
            "Rules:\n"
            "1. Output strictly in English.\n"
            "2. Return EXACTLY 3 replies with tones: short, confident, clarify.\n"
            "3. Never invent fake experience or mention excluded_projects.\n"
            "4. No clichés, no em/en dashes, no emojis.\n"
            "Return strict JSON:\n"
            '{"detected_topic": "salary_negotiation|test_task|call_invite|offer|rejection|screening|general", '
            '"red_flags": ["..."], '
            '"replies": [{"tone": "short", "label": "Short and direct", "text": "..."}, '
            '{"tone": "confident", "label": "Confident and structured", "text": "..."}, '
            '{"tone": "clarify", "label": "With a clarifying question", "text": "..."}]}'
        )
    else:
        gender_instr = {
            "female": "Строго женский род 1-го лица (ознакомилась, готова, рада, заинтересована).",
            "male": "Строго мужской род 1-го лица (ознакомился, готов, рад, заинтересован).",
            "neutral": "Нейтральная подача без родовых глаголов 1-го лица.",
            "auto": "Естественная форма без канцелярита.",
        }[gm]
        system_prompt = (
            "Ты помогаешь кандидату спокойно и по-человечески ответить рекрутеру.\n"
            "Строгие правила:\n"
            "1. Пиши строго на естественном русском языке без штампов и канцелярита.\n"
            f"2. {gender_instr}\n"
            "3. Верни РОВНО 3 ответа с тонами: short, confident, clarify.\n"
            "4. НЕ выдумывай фейковый опыт и НЕ упоминай excluded_projects.\n"
            "5. НЕ используй длинные/средние тире и эмодзи.\n"
            "Верни строго JSON:\n"
            '{"detected_topic": "salary_negotiation|test_task|call_invite|offer|rejection|screening|general", '
            '"red_flags": ["..."], '
            '"replies": [{"tone": "short", "label": "Коротко и по делу", "text": "..."}, '
            '{"tone": "confident", "label": "Уверенно и структурно", "text": "..."}, '
            '{"tone": "clarify", "label": "С уточняющим вопросом", "text": "..."}]}'
        )

    user_prompt = (
        f"ВАКАНСИЯ: {vc['title']} | {vc['company']} | {vc['salary'] or 'не указана'}\n"
        f"ОЖИДАНИЯ ПО ЗП ИЗ ПРОФИЛЯ: {pf['salary_expectation'] or 'не указаны'}\n"
        f"ПОЖЕЛАНИЕ КАНДИДАТА: {goal_clean or 'не задано'}\n"
        f"ИСКЛЮЧЁННЫЕ ПРОЕКТЫ: {', '.join(pf['excluded_projects'][:6]) or 'нет'}\n\n"
        f"СООБЩЕНИЕ ОТ HR:\n{hr_text[:2500]}"
    )

    parsed = call_router_structured(llm_router, system_prompt, user_prompt, _HrReplySchema)
    if not isinstance(parsed, _HrReplySchema):
        return _clean_deep(
            {
                "ok": True,
                "detected_topic": topic,
                "red_flags": red_flags,
                "replies": fallback_replies,
            }
        )

    by_tone: dict[str, dict[str, str]] = {}
    for item in parsed.replies:
        tone = item.tone.strip().lower()
        txt = _clean_str(item.text)
        if tone not in _VALID_TONES or not txt:
            continue
        if contains_deception_advice(txt) or violates_honesty(txt, **guard_ctx):
            continue
        txt = _apply_gender_mode(txt, gm, lang)
        by_tone[tone] = {
            "tone": tone,
            "label": _clean_str(item.label),
            "text": txt,
        }

    final_replies: list[dict[str, str]] = []
    for fb in fallback_replies:
        tone = fb["tone"]
        hit = by_tone.get(tone)
        if hit:
            final_replies.append(
                {
                    "tone": tone,
                    "label": hit["label"] or fb["label"],
                    "text": hit["text"],
                }
            )
        else:
            final_replies.append(dict(fb))

    merged_flags = list(red_flags)
    seen_flags = {f.lower() for f in merged_flags}
    for rf in parsed.red_flags:
        clean_rf = _clean_str(rf)
        if clean_rf and clean_rf.lower() not in seen_flags:
            seen_flags.add(clean_rf.lower())
            merged_flags.append(clean_rf)

    valid_topics = {
        "salary_negotiation",
        "test_task",
        "call_invite",
        "offer",
        "rejection",
        "screening",
        "general",
    }
    parsed_topic = _clean_str(parsed.detected_topic).lower()
    final_topic = parsed_topic if parsed_topic in valid_topics else topic

    return _clean_deep(
        {
            "ok": True,
            "detected_topic": final_topic,
            "red_flags": merged_flags[:5],
            "replies": final_replies[:3],
        }
    )
