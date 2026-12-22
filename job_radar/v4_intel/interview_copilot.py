"""Честная подготовка к собеседованию и тестовым заданиям по конкретной вакансии."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator

from job_radar.v4_intel.resume_tailor import (
    build_honesty_guard_context,
    call_router_structured,
    contains_deception_advice,
    extract_canonical_skills,
    extract_profile_facts,
    extract_profile_skill_sets,
    sanitize_dashes_deep,
    to_plain_dict,
    violates_honesty,
)

_HUMAN_ONLY_RE = re.compile(
    r"(?:без\s+(?:помощи\s+|использования\s+)?(?:ии|нейросет\w*|chatgpt|gpt|ai)\b|"
    r"не\s+используй(?:те)?\s+(?:ии|нейросет\w*|chatgpt|gpt|ai)\b|"
    r"своими\s+словами\s*,?\s*без\s+(?:ии|нейросет\w*|ai)\b)",
    re.IGNORECASE,
)

_TEST_TASK_MENTION_RE = re.compile(
    r"(?:тестов\w*\s+задан\w*|live[\s\-]?cod\w*|лайвкод\w*|coding\s+challenge|take[\s\-]?home|практическ\w*\s+задан\w*)",
    re.IGNORECASE,
)

_ENGLISH_MENTION_RE = re.compile(
    r"(?:\benglish\b|\bанглийск\w*|\b[bc][12]\b|\bupper[\s\-]?intermediate\b|\bfluent\b)",
    re.IGNORECASE,
)


class _LikelyQuestionModel(BaseModel):
    question: str = ""
    honest_answer_angle: str = ""


class _InterviewPrepSchema(BaseModel):
    role_summary: str = ""
    likely_questions: list[_LikelyQuestionModel] = Field(default_factory=list)
    gap_talking_points: list[str] = Field(default_factory=list)
    questions_to_ask: list[str] = Field(default_factory=list)
    test_task_tips: list[str] = Field(default_factory=list)

    @field_validator("role_summary", mode="before")
    @classmethod
    def _coerce_summary(cls, v: Any) -> str:
        return str(v or "").strip()

    @field_validator("gap_talking_points", "questions_to_ask", "test_task_tips", mode="before")
    @classmethod
    def _coerce_str_list(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x or "").strip()]
        if isinstance(v, str):
            return [ln.strip(" -•*\t") for ln in v.splitlines() if ln.strip(" -•*\t")]
        return []

    @field_validator("likely_questions", mode="before")
    @classmethod
    def _coerce_questions(cls, v: Any) -> list[Any]:
        if not v:
            return []
        items = [v] if isinstance(v, (Mapping, str)) else (list(v) if isinstance(v, list) else [])
        out: list[Any] = []
        for item in items:
            if isinstance(item, _LikelyQuestionModel):
                out.append(item)
            elif isinstance(item, Mapping):
                q = str(item.get("question") or "").strip()
                a = str(
                    item.get("honest_answer_angle") or item.get("answer_angle") or item.get("angle") or ""
                ).strip()
                if q:
                    out.append({"question": q, "honest_answer_angle": a})
            elif isinstance(item, str) and item.strip():
                txt = item.strip()
                if "?" in txt:
                    q_part, a_part = txt.split("?", 1)
                    out.append(
                        {
                            "question": f"{q_part.strip()}?",
                            "honest_answer_angle": a_part.strip(" -:\u2014\u2013"),
                        }
                    )
        return out


def _extract_vacancy_context(vacancy: Any) -> dict[str, Any]:
    v = to_plain_dict(vacancy)
    description = str(v.get("description") or "").strip()
    checklist: list[str] = []
    raw_cl = v.get("apply_checklist") or v.get("apply_checklist_json")
    if isinstance(raw_cl, list):
        checklist = [str(x).strip() for x in raw_cl if str(x or "").strip()]
    elif isinstance(raw_cl, str) and raw_cl.strip():
        try:
            parsed = json.loads(raw_cl)
            if isinstance(parsed, list):
                checklist = [str(x).strip() for x in parsed if str(x or "").strip()]
        except Exception:
            checklist = [ln.strip() for ln in raw_cl.splitlines() if ln.strip()]

    audit_verdict = str(v.get("audit_verdict") or "").strip().lower()
    if not audit_verdict and isinstance(v.get("deep_audit_json"), str) and v["deep_audit_json"].strip():
        try:
            aud = json.loads(v["deep_audit_json"])
            if isinstance(aud, dict):
                audit_verdict = str(aud.get("verdict") or "").strip().lower()
                if not checklist and isinstance(aud.get("application_requirements"), list):
                    checklist = [str(x).strip() for x in aud["application_requirements"] if str(x or "").strip()]
        except Exception:
            pass

    has_test = bool(v.get("has_test")) or bool(_TEST_TASK_MENTION_RE.search(description))
    human_only = bool(_HUMAN_ONLY_RE.search(description))
    mentions_english = bool(_ENGLISH_MENTION_RE.search(f"{v.get('title') or ''} {description}"))

    return {
        "title": str(v.get("title") or "").strip() or "Целевая вакансия",
        "company": str(v.get("company") or "").strip() or "Компания не указана",
        "salary": str(v.get("salary") or "").strip(),
        "location": str(v.get("location") or "").strip(),
        "summary": str(v.get("summary") or "").strip(),
        "pros": str(v.get("pros") or "").strip(),
        "cons": str(v.get("cons") or "").strip(),
        "red_flags": str(v.get("red_flags") or "").strip(),
        "ats_gaps": str(v.get("ats_gaps") or "").strip(),
        "description": description,
        "checklist": checklist[:6],
        "audit_verdict": audit_verdict,
        "has_test": has_test,
        "human_only": human_only,
        "mentions_english": mentions_english,
    }


def _split_short_clauses(raw: str, limit: int = 4) -> list[str]:
    if not raw:
        return []
    parts = [p.strip(" -•*\t.") for p in re.split(r"[\n;]+", raw) if p.strip(" -•*\t.")]
    return parts[:limit]


def _pick_relevant_cases(cases: list[str], vac_blob: str, limit: int = 2) -> list[str]:
    if not cases:
        return []
    vac_toks = set(re.findall(r"[a-zа-яё0-9+#]{3,}", vac_blob.lower().replace("ё", "е")))
    scored: list[tuple[int, int, str]] = []
    for idx, c in enumerate(cases):
        c_toks = set(re.findall(r"[a-zа-яё0-9+#]{3,}", c.lower().replace("ё", "е")))
        overlap = len(vac_toks & c_toks)
        scored.append((overlap, -idx, c))
    scored.sort(reverse=True)
    return [c for _, _, c in scored[:limit]]


def _build_fallback_interview_prep(vc: dict[str, Any], pf: dict[str, Any]) -> dict[str, Any]:
    """Детерминированный честный план подготовки к собеседованию без вызовов LLM."""
    vac_blob = f"{vc['title']} {vc['description'][:2500]} {vc['pros']} {vc['cons']} {vc['ats_gaps']}"
    vac_skills = sorted(extract_canonical_skills(vac_blob))

    # Переиспользуем единый экстрактор тиров (с очисткой отрицаний в bio и приоритетом hard_no_claims)
    hands_on_set, other_pos_set, hard_no_set = extract_profile_skill_sets(pf)
    ai_set = extract_canonical_skills("\n".join(pf["ai_assisted_stack"])) - hard_no_set
    excluded_low = [x.lower() for x in pf["excluded_projects"] if x]

    matched_hands_on = [s for s in vac_skills if s in hands_on_set]
    matched_ai = [s for s in vac_skills if s in ai_set and s not in hands_on_set]
    matched_other = [s for s in vac_skills if s in other_pos_set and s not in hands_on_set and s not in ai_set]
    gap_skills = [
        s for s in vac_skills if s not in hands_on_set and s not in ai_set and s not in other_pos_set
    ]
    hard_no_hits = [s for s in vac_skills if s in hard_no_set]

    relevant_cases = _pick_relevant_cases(pf["cases"], vac_blob, limit=2)
    cons_items = _split_short_clauses(vc["cons"], limit=3)
    ats_items = _split_short_clauses(vc["ats_gaps"], limit=3)
    red_flags = _split_short_clauses(vc["red_flags"], limit=2)

    # 1. role_summary
    summary_parts = [f"Позиция: {vc['title']} в компании {vc['company']}."]
    if vc["salary"] and vc["salary"].lower() not in ("не указана", "см. пост", "см. описание"):
        summary_parts.append(f"Указанный ориентир по оплате: {vc['salary']}.")
    if vc["summary"]:
        summary_parts.append(vc["summary"][:280])
    elif vac_skills:
        summary_parts.append(f"Ключевые технологические требования в описании: {', '.join(vac_skills[:5])}.")

    strong_union = matched_hands_on + matched_other
    if strong_union:
        summary_parts.append(f"Опора из твоего реального опыта: {', '.join(strong_union[:4])}.")
    if matched_ai:
        summary_parts.append(
            f"Стек с ИИ-ассистированием: {', '.join(matched_ai[:3])} (подавай честно, через контроль результата)."
        )
    if gap_skills:
        summary_parts.append(f"Основные зазоры по требованиям: {', '.join(gap_skills[:3])}.")
    role_summary = " ".join(summary_parts)

    # 2. likely_questions
    likely_questions: list[dict[str, str]] = []

    if strong_union:
        lead_sk = ", ".join(strong_union[:3])
        case_ref = f" Привяжи ответ к конкретному кейсу: {relevant_cases[0][:140]}." if relevant_cases else ""
        likely_questions.append(
            {
                "question": f"Расскажите про практические задачи, которые вы решали с {lead_sk}: какая была цель и результат?",
                "honest_answer_angle": (
                    f"Разбери 1-2 реальных примера с {lead_sk}: входные данные, твои действия руками и итоговая польза."
                    f"{case_ref}"
                ),
            }
        )
    else:
        case_ref = f" Опирайся на реальный пример: {relevant_cases[0][:140]}." if relevant_cases else ""
        likely_questions.append(
            {
                "question": f"Какие из ваших прошлых задач ближе всего к роли «{vc['title']}»?",
                "honest_answer_angle": (
                    "Сфокусируйся на переносимых навыках из профиля: как разбираешь задачу, проверяешь данные и доводишь "
                    f"решение до рабочего состояния без преувеличения статуса проектов.{case_ref}"
                ),
            }
        )

    if matched_ai:
        ai_sk = ", ".join(matched_ai[:3])
        likely_questions.append(
            {
                "question": f"Насколько самостоятельно вы работаете с {ai_sk} без подсказок и шаблонов?",
                "honest_answer_angle": (
                    f"Отвечай прямо: {ai_sk} используешь в связке с ИИ-инструментами, при этом сам ставишь задачу, "
                    "проверяешь логику, прогоняешь краевые случаи и отвечаешь за работоспособность итогового решения."
                ),
            }
        )

    if gap_skills or cons_items or ats_items:
        gap_focus = ", ".join(gap_skills[:2]) if gap_skills else (cons_items[0] if cons_items else ats_items[0])
        likely_questions.append(
            {
                "question": f"В вакансии требуется {gap_focus}: есть ли у вас коммерческий опыт по этому пункту?",
                "honest_answer_angle": (
                    f"Честно обозначь, что коммерческой практики по {gap_focus} пока нет, "
                    "покажи ближайший смежный опыт из профиля и конкретный план, за сколько дней закроешь базовые задачи."
                ),
            }
        )

    if vc["mentions_english"] and pf["en_is_non_fluent"]:
        likely_questions.append(
            {
                "question": "Какой у вас реальный уровень английского в работе?",
                "honest_answer_angle": (
                    f"Назови точный уровень из профиля ({pf['en_level']}). Подчеркни, что техническую документацию "
                    "и переписку закрываешь спокойно, но не обещай свободный устный C1."
                ),
            }
        )

    likely_questions.append(
        {
            "question": "Как вы отлаживаете сломанный процесс или ошибку в незнакомой системе?",
            "honest_answer_angle": (
                "Покажи дисциплину разбора: воспроизведение проблемы, изоляция причины по логам и данным, "
                "проверка гипотез на малом примере и фиксация решения."
            ),
        }
    )

    if len(likely_questions) < 4:
        likely_questions.append(
            {
                "question": "Как вы оцениваете сроки и сообщаете команде, если задача оказалась сложнее плана?",
                "honest_answer_angle": (
                    "Опирайся на реальную практику: декомпозиция на короткие шаги, раннее предупреждение о блокерах "
                    "и демонстрация промежуточного результата вместо молчаливого срыва сроков."
                ),
            }
        )

    if len(likely_questions) < 4:
        likely_questions.append(
            {
                "question": "Как вы проверяете качество своего результата перед передачей задачи заказчику?",
                "honest_answer_angle": (
                    "Опиши понятный цикл проверки: сверка с требованиями, тест на граничных и пустых данных, "
                    "фиксация ограничений и короткая инструкция для команды."
                ),
            }
        )

    # 3. gap_talking_points
    gap_talking_points: list[str] = []
    if hard_no_hits:
        gap_talking_points.append(
            f"Жесткая граница честности: не заявляй опыт в {', '.join(hard_no_hits[:3])}. "
            "Прямо скажи, что это вне текущего профиля, и уточни, критично ли это с первого дня."
        )
    for g in gap_skills[:2]:
        if g not in hard_no_hits:
            gap_talking_points.append(
                f"По пробелу «{g}»: честно подтверди отсутствие коммерческого стажа, покажи смежный инструмент из своего "
                "стека и готовность освоить рабочие сценарии на тестовой задаче."
            )
    for c_item in cons_items[:2]:
        gap_talking_points.append(
            f"Разбор замечания «{c_item[:110]}»: признай ограничение без оправданий и переведи разговор "
            "в реальные задачи испытательного срока."
        )
    if matched_ai:
        gap_talking_points.append(
            f"По стеку с ИИ ({', '.join(matched_ai[:3])}): подчеркивай скорость прототипирования и строгую "
            "проверку результата, не выдавая AI-assisted опыт за многолетнюю ручную разработку."
        )
    if pf["honesty_rules"] and not any(ex in pf["honesty_rules"].lower() for ex in excluded_low):
        gap_talking_points.append(f"Ориентир честности профиля: {pf['honesty_rules'][:180]}")
    if not gap_talking_points:
        gap_talking_points.append(
            "Если на интервью всплывет незнакомый инструмент, фиксируй это спокойно и прямо: "
            "озвучивай реальный опыт и предлагай понятный шаг для быстрого входа в задачу."
        )

    # 4. questions_to_ask
    questions_to_ask: list[str] = [
        "Какие 2-3 конкретные задачи нужно закрыть за первые 30-60 дней, чтобы испытательный срок считался успешным?",
        "Как у вас устроена приемка работы и обратная связь в команде: ревью, чек-листы или регулярные синки?",
    ]
    if matched_ai or pf["ai_assisted_stack"]:
        questions_to_ask.append(
            "Как команда относится к использованию ИИ-ассистентов в рабочих задачах и какие действуют ограничения по безопасности данных?"
        )
    if not vc["salary"] or vc["salary"].lower() in ("не указана", "см. пост", "см. описание"):
        questions_to_ask.append(
            "Какой бюджет заложен на эту позицию и как устроен пересмотр оплаты после испытательного срока?"
        )
    if red_flags or vc["audit_verdict"] in ("suspicious", "high_risk"):
        flag_note = f" (в том числе по сигналу: {red_flags[0][:90]})" if red_flags else ""
        questions_to_ask.append(
            f"Проясните формат работы, тип оформления и ожидания по графику до выхода{flag_note}."
        )
    else:
        questions_to_ask.append(
            "Кто будет основным заказчиком задач на этой роли и с кем предстоит взаимодействовать чаще всего?"
        )

    # 5. test_task_tips
    test_task_tips: list[str] = []
    if vc["human_only"]:
        test_task_tips.append(
            "В вакансии есть прямое требование выполнять отклик или задание без ИИ: напиши ответы и решение "
            "строго самостоятельно, чтобы не нарушить условие отбора."
        )
    if vc["has_test"]:
        test_task_tips.append(
            "В вакансии упоминается тестовое задание: заранее уточни лимит времени, формат сдачи и допустимость ИИ-инструментов."
        )
    else:
        test_task_tips.append(
            "Если предложат тестовое задание, сначала зафиксируй критерии оценки и ориентир по времени (оптимально 2-4 часа)."
        )
    test_task_tips.append(
        "Приложи короткий README с допущениями, шагами запуска и проверкой краевых случаев: аккуратная подача часто важнее лишней сложности."
    )
    test_task_tips.append(
        "Не выполняй бесплатно объемные боевые задачи на 2-3 дня работы: предлагай короткий оплачиваемый пилот или разбор кейса на созвоне."
    )

    return {
        "role_summary": role_summary,
        "likely_questions": likely_questions[:6],
        "gap_talking_points": gap_talking_points[:5],
        "questions_to_ask": questions_to_ask[:5],
        "test_task_tips": test_task_tips[:5],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _post_validate_prep(
    parsed: _InterviewPrepSchema,
    fallback: dict[str, Any],
    pf: dict[str, Any],
) -> dict[str, Any]:
    """Очищает LLM-вывод через единый Anti-Lying Guard и гарантирует полноту всех полей контракта."""
    guard_ctx = build_honesty_guard_context(pf)
    excluded_low: list[str] = guard_ctx["excluded_low"]

    def _is_bad(txt: str) -> bool:
        return violates_honesty(txt, **guard_ctx)

    role_summary = parsed.role_summary.strip()
    if not role_summary or _is_bad(role_summary):
        role_summary = fallback["role_summary"]

    clean_questions: list[dict[str, str]] = []
    seen_q: set[str] = set()
    for item in parsed.likely_questions:
        q = item.question.strip()
        a = item.honest_answer_angle.strip()
        if not q or not a:
            continue
        # Если сам вопрос провоцирует обман или сливает закрытый проект — отбрасываем пару целиком
        if contains_deception_advice(q) or any(ex in q.lower() for ex in excluded_low):
            continue
        if _is_bad(a):
            a = (
                "Отвечай строго по фактам профиля: опирайся на реальные задачи и прямо обозначай границы опыта "
                "без преувеличения коммерческого стажа."
            )
        low_q = q.lower()
        if low_q not in seen_q:
            seen_q.add(low_q)
            clean_questions.append({"question": q, "honest_answer_angle": a})
        if len(clean_questions) >= 6:
            break

    for fb_item in fallback["likely_questions"]:
        if len(clean_questions) >= 4:
            break
        low_q = fb_item["question"].lower()
        if low_q not in seen_q:
            seen_q.add(low_q)
            clean_questions.append(dict(fb_item))

    def _clean_list(raw_items: list[str], fb_items: list[str], min_len: int, max_len: int) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for txt in raw_items:
            s = txt.strip()
            if not s or _is_bad(s):
                continue
            key = s.lower()
            if key not in seen:
                seen.add(key)
                out.append(s)
            if len(out) >= max_len:
                break
        for fb in fb_items:
            if len(out) >= min_len:
                break
            key = fb.lower()
            if key not in seen:
                seen.add(key)
                out.append(fb)
        return out

    return {
        "role_summary": role_summary,
        "likely_questions": clean_questions,
        "gap_talking_points": _clean_list(parsed.gap_talking_points, fallback["gap_talking_points"], 2, 5),
        "questions_to_ask": _clean_list(parsed.questions_to_ask, fallback["questions_to_ask"], 3, 5),
        "test_task_tips": _clean_list(parsed.test_task_tips, fallback["test_task_tips"], 3, 5),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def generate_interview_prep(
    vacancy: dict[str, Any] | None,
    profile: dict[str, Any] | Any = None,
    router: Any = None,
) -> dict[str, Any]:
    """Генерирует честный план подготовки к собеседованию и тестовым заданиям по вакансии.

    При отсутствии или сбое `router` безопасно возвращает детерминированный план без исключений.
    Гарантирует отсутствие длинных и средних тире во всех текстовых полях.
    """
    vc = _extract_vacancy_context(vacancy)
    pf = extract_profile_facts(profile)
    fallback = _build_fallback_interview_prep(vc, pf)

    if router is not None:
        lang_lines = ", ".join(f"{k}: {v}" for k, v in pf["languages"].items()) or "не указаны"
        excl_line = ", ".join(pf["excluded_projects"][:6]) or "нет"
        system_prompt = (
            "Ты честный карьерный наставник и технический интервьюер.\n"
            "Подготовь практический план к собеседованию по конкретной вакансии на чистом русском языке.\n"
            "СТРОГИЕ ПРАВИЛА ЧЕСТНОСТИ И СТИЛЯ:\n"
            "1. ЗАПРЕЩЕНО советовать кандидату врать, приписывать несуществующий коммерческий опыт или скрывать использование ИИ.\n"
            "2. Различай hands_on_experience (опыт руками), ai_assisted_stack (работа через ИИ с личной проверкой) "
            "и hard_no_claims (строго не заявлять).\n"
            "3. Уважай реальный уровень языков и не упоминай закрытые проекты из списка excluded_projects.\n"
            "4. НЕ используй длинные и средние тире (только обычный дефис '-' или двоеточие ':').\n\n"
            "ВЕРНИ СТРОГО JSON:\n"
            "{\n"
            '  "role_summary": "2-3 предложения о сути роли и честном совпадении",\n'
            '  "likely_questions": [{"question": "вопрос", "honest_answer_angle": "честный угол ответа"}],\n'
            '  "gap_talking_points": ["как честно проговорить пробелы"],\n'
            '  "questions_to_ask": ["умные вопросы работодателю"],\n'
            '  "test_task_tips": ["практические советы по тестовому заданию"]\n'
            "}"
        )
        user_prompt = (
            f"ПРОФИЛЬ КАНДИДАТА:\n"
            f"Трек: {pf['name'] or 'не указан'}\n"
            f"О себе: {pf['bio'][:700]}\n"
            f"Опыт руками (hands_on_experience): {'; '.join(pf['hands_on_experience'][:6]) or 'не указан'}\n"
            f"Стек с ИИ (ai_assisted_stack): {'; '.join(pf['ai_assisted_stack'][:6]) or 'нет'}\n"
            f"Запрещено заявлять (hard_no_claims): {'; '.join(pf['hard_no_claims'][:6]) or 'нет'}\n"
            f"Языки: {lang_lines}\n"
            f"Закрытые проекты (не упоминать): {excl_line}\n"
            f"Правила честности: {pf['honesty_rules'][:250] or 'не заданы'}\n"
            f"Подтвержденные кейсы: {'; '.join(pf['cases'][:4]) or 'нет'}\n\n"
            f"ВАКАНСИЯ: {vc['title']} | {vc['company']} | {vc['salary'] or 'ЗП не указана'}\n"
            f"Плюсы: {vc['pros'][:300]}\n"
            f"Пробелы (cons): {vc['cons'][:300]}\n"
            f"ATS-зазоры: {vc['ats_gaps'][:250]}\n"
            f"Красные флаги: {vc['red_flags'][:250]}\n"
            f"Тестовое задание: {'да' if vc['has_test'] else 'не указано'}\n\n"
            f"ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ:\n{vc['description'][:2200]}"
        )
        parsed = call_router_structured(router, system_prompt, user_prompt, _InterviewPrepSchema)
        if isinstance(parsed, _InterviewPrepSchema):
            result = _post_validate_prep(parsed, fallback, pf)
            return sanitize_dashes_deep(result)

    return sanitize_dashes_deep(fallback)
