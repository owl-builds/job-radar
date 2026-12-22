"""Динамическая сборка системных и пользовательских промптов строго из ProfileConfig + Self-Learning фидбек."""

from __future__ import annotations

from typing import Any

from job_radar.config_schema import ProfileConfig
from job_radar.llm.learner import (
    find_similar_feedback_vacancies,
    find_similar_letter_examples,
    format_similar_feedback_for_prompt,
)
from job_radar.sources.base import Vacancy

PHASE2_MAX_DESC_CHARS = 15000
PHASE2_TAIL_DESC_CHARS = 4000

_COVER_LETTER_FEW_SHOT_BLOCK = """ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВЫХ И ЧЕСТНЫХ ПИСЕМ (FEW-SHOT: ориентируйся на структуру, живой ритм, абзацы \\n\\n, честную подачу без пафоса, БЕЗ длинных тире и предметность, но пиши СТРОГО под текущую вакансию и реальные факты профиля кандидата; НИКОГДА не копируй вымышленные контакты или названия из этих примеров):

Пример 1 (продуктовая / AI-вакансия с просьбой в конце указать причину интереса и Telegram):
---
Здравствуйте!

Откликаюсь на позицию Junior AI / Product Builder: понравилось, что вы ищете не формального составителя ТЗ, а человека, который собирает рабочие прототипы и ботов, проверяет их глазами на реальных сценариях и доводит до запуска. Мне близок такой формат: сейчас собираю и довожу проекты до рабочего состояния в связке с ИИ-агентами, разбираюсь в общей логике, отлавливаю баги по логам и руками.

Из похожего уже собирал на практике:
- VideoPipeline (личный портфолийный проект, демо в портфолио): локальный сервис автоматической сборки коротких видео от черновика сценария и озвучки до субтитров и финального монтажа с управлением через веб-панель и Telegram-бота.
- PriceCleaner (портфолийный проект): веб-утилита очистки грязных прайсов поставщиков в валидные XML-фиды с наглядным отчётом об ошибках.
- Внутренние утилиты автоматизации (реальный рабочий опыт в ИТ-отделе): скрипты, которые разбирали выгрузки отчётности по сменам вместо ручной сводки в Excel и снимали рутинные операции.

Почему интересна именно ваша команда: у вас живой продукт, где можно быстро собирать прикладные сценарии с ИИ и сразу видеть, чем реально пользуются люди.

Портфолио и демо: <portfolio_url из профиля>
Telegram для связи: <telegram_contact из профиля>
---

Пример 2 (вакансия с чек-листом вопросов, вопросом об ошибке ИИ-агента, просьбой указать email и личным блоком «без ИИ»):
---
Здравствуйте!

Отвечаю по пунктам из описания вакансии (сразу честно обозначу границы своего опыта строго по профилю):

1. Проект, собранный с ИИ, и разделение ролей:
- PriceCleaner (портфолийный проект): веб-сервис очистки таблиц и сборки фидов. Агент писал основную часть кода и интерфейсов по моим задачам, а я проверял выдачу на реальных файлах, разбирал логи при сбоях, ловил краевые случаи и доводил сценарии до стабильной работы.

2. Случай, когда ИИ-агент ошибся, а я это заметил:
- <реальный случай СТРОГО из блока real_cases профиля; если подходящего нет - заглушка [НАПИСАТЬ ОТ РУКИ: ...]>

3. Ответ на ваш вопрос «напишите сами, без ИИ»:
[НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя - без ИИ, своими словами]

Email для связи: <реальный email из профиля ИЛИ [УКАЗАТЬ_EMAIL] если в профиле пусто>
Портфолио и проекты: <portfolio_url из профиля>
Telegram для связи: <telegram_contact из профиля>
---"""


_COVER_LETTER_FEW_SHOT_FEMALE = """ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВЫХ И ЧЕСТНЫХ ПИСЕМ (FEW-SHOT, ЖЕНСКИЙ РОД: ориентируйся на структуру, живой ритм, абзацы \\n\\n, честную подачу без пафоса, СТРОГО женский род от первого лица и БЕЗ длинных тире; пиши строго под текущую вакансию и реальные факты профиля кандидата):

Пример 1:
---
Здравствуйте!

Откликаюсь на позицию в вашей команде: понравилось, что задачи сфокусированы на практическом результате и понятных рабочих процессах без лишней бюрократии. Мне близок такой формат: в работе опираюсь на системный подход, внимательно проверяю детали на реальных сценариях и довожу задачи до стабильного результата.

Из релевантного опыта на практике вела и собирала:
- <Реальный кейс или проект №1 из профиля кандидата с конкретной решённой задачей и честным статусом>.
- <Реальный кейс или проект №2 из профиля кандидата с понятным прикладным результатом>.

Буду рада обсудить задачи подробнее и подключиться к работе.

Портфолио / ссылки: <portfolio_url из профиля>
Telegram для связи: <telegram_contact из профиля>
---"""

_COVER_LETTER_FEW_SHOT_NEUTRAL = """ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВЫХ И ЧЕСТНЫХ ПИСЕМ (FEW-SHOT, НЕЙТРАЛЬНАЯ ПОДАЧА БЕЗ РОДОВЫХ ОКОНЧАНИЙ: используй настоящее время и безличные конструкции без форм «готов/готова», «рад/рада», «работал/работала» и БЕЗ длинных тире):

Пример 1:
---
Здравствуйте!

Откликаюсь на позицию в вашей команде: близка практическая направленность задач и фокус на рабочем результате. В работе фокусируюсь на понятной структуре процессов, проверке граничных сценариев и доведении задач до стабильного запуска.

Из похожего опыта удалось выстроить и реализовать на практике:
- <Реальный кейс или проект №1 из профиля кандидата с конкретной решённой задачей>.
- <Реальный кейс или проект №2 из профиля кандидата с прикладным результатом>.

С интересом обсужу задачи команды, могу подключиться к диалогу в удобное время.

Портфолио / ссылки: <portfolio_url из профиля>
Telegram для связи: <telegram_contact из профиля>
---"""

_COVER_LETTER_FEW_SHOT_EN = """REFERENCE EXAMPLES OF NATURAL, HONEST COVER LETTERS IN BUSINESS ENGLISH (FEW-SHOT: keep clear \\n\\n paragraphs, specific facts from the candidate profile, zero corporate cliches, and NEVER use em-dashes or en-dashes - use standard hyphens, colons, or commas):

Example 1:
---
Hello!

I am applying for this role because your team focuses on practical execution and shipping reliable workflows rather than formal bureaucracy. In my day-to-day work, I focus on clear process logic, hands-on verification on real scenarios, and bringing tasks to stable delivery.

Relevant hands-on projects and experience from my background:
- <Verified project or work case #1 from candidate profile with the concrete problem solved>.
- <Verified project or work case #2 from candidate profile with measurable or clear outcome>.

I would be glad to discuss how my experience fits your current priorities.

Portfolio: <portfolio_url from profile>
Telegram: <telegram_contact from profile>
Email: <email from profile>
---"""


def _select_cover_letter_few_shot(gender_mode: str, target_language: str) -> str:
    if target_language == "en":
        return _COVER_LETTER_FEW_SHOT_EN
    if gender_mode == "female":
        return _COVER_LETTER_FEW_SHOT_FEMALE
    if gender_mode == "neutral":
        return _COVER_LETTER_FEW_SHOT_NEUTRAL
    return _COVER_LETTER_FEW_SHOT_BLOCK


def format_description_for_phase2(
    description: str,
    *,
    max_chars: int = PHASE2_MAX_DESC_CHARS,
    tail_chars: int = PHASE2_TAIL_DESC_CHARS,
) -> str:
    """Готовит текст вакансии для Фазы 2 без потери конца описания (где лежат вопросы, кодовые слова и контакты).

    До `max_chars` (15 000 символов по умолчанию) передаёт текст целиком.
    Если текст длиннее — сохраняет содержательное начало и ОБЯЗАТЕЛЬНО последние `tail_chars` (4 000) символов целиком.
    """
    text = (description or "").strip()
    if not text:
        return "(описание отсутствует)"
    if len(text) <= max_chars:
        return text

    safe_tail = min(tail_chars, max(1000, max_chars // 2))
    marker = (
        "\n\n... [средняя часть длинного описания сокращена; ниже — ПОЛНЫЙ КОНЕЦ ОПИСАНИЯ "
        "с условиями, вопросами и требованиями к отклику] ...\n\n"
    )
    head_len = max(1000, max_chars - safe_tail - len(marker))
    return f"{text[:head_len].rstrip()}{marker}{text[-safe_tail:].lstrip()}"


class PromptBuilder:
    """Генерирует универсальные промпты под любой профиль, стек, грейд, язык, правила обучения и историю фидбека."""

    def __init__(
        self,
        profile: ProfileConfig,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
        learning_rules: list[dict[str, Any]] | None = None,
        decided_vacancies: list[dict[str, Any]] | None = None,
        letter_examples: list[dict[str, Any]] | None = None,
    ) -> None:
        self.profile = profile
        self.feedback_examples = feedback_examples or {}
        self.decided_vacancies = [dict(r) for r in (decided_vacancies or []) if isinstance(r, dict)]
        self.letter_examples = [dict(r) for r in (letter_examples or []) if isinstance(r, dict)]
        if learning_rules is not None:
            self.learning_rules = [dict(r) for r in learning_rules if isinstance(r, dict)]
        else:
            self.learning_rules = [
                {
                    "scope": r.scope,
                    "rule_text": r.rule_text,
                    "enabled": bool(r.enabled),
                }
                for r in (profile.learning_rules or [])
                if r.enabled and str(r.rule_text or "").strip()
            ]

    def _effective_language(self) -> str:
        tl = str(getattr(self.profile, "target_language", "") or "").strip().lower()
        if tl in ("ru", "en"):
            return tl
        lg = str(getattr(self.profile, "language", "ru") or "ru").strip().lower()
        return "en" if lg == "en" else "ru"

    def _effective_gender_mode(self) -> str:
        gm = str(getattr(self.profile, "gender_mode", "auto") or "auto").strip().lower()
        if gm in ("female", "male", "neutral"):
            return gm
        bio_low = f"{self.profile.name or ''}\n{self.profile.bio or ''}".lower()
        if any(w in bio_low for w in ("работала ", "занималась ", "готова ", "вела ", "разрабатывала ")):
            return "female"
        if any(w in bio_low for w in ("работал ", "занимался ", "готов ", "разрабатывал ")):
            return "male"
        return "auto"

    def _build_gender_and_language_directive(self) -> str:
        eff_lang = self._effective_language()
        gm = self._effective_gender_mode()
        lines: list[str] = ["ЯЗЫК И ГРАММАТИЧЕСКИЙ РОД ПИСЬМА (ОБЯЗАТЕЛЬНОЕ ТРЕБОВАНИЕ):"]
        if eff_lang == "en":
            lines.append(
                "- Язык письма: естественный деловой английский (natural business English) без канцелярита, "
                "без штампов вроде 'thrilled to apply' / 'rockstar' / 'synergy' и СТРОГО БЕЗ длинных или средних тире (`—`, `–` -> используй только обычный дефис `-`, запятую или двоеточие)."
            )
            return "\n".join(lines)

        lines.append("- Язык письма: живой деловой русский язык без канцелярита и СТРОГО БЕЗ длинных или средних тире (`—`, `–`).")
        if gm == "female":
            lines.append(
                "- Грамматический род автора (1-е лицо): СТРОГО ЖЕНСКИЙ РОД («работала», «готова», «вела», «собирала», «изучила», «буду рада»). "
                "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНЫ мужские формы от первого лица («работал», «готов», «вёл», «собирал», «буду рад»)!"
            )
        elif gm == "male":
            lines.append(
                "- Грамматический род автора (1-е лицо): СТРОГО МУЖСКОЙ РОД («работал», «готов», «вёл», «собирал», «изучил», «буду рад»). "
                "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНЫ женские формы от первого лица («работала», «готова», «вела», «собирала», «буду рада»)!"
            )
        elif gm == "neutral":
            lines.append(
                "- Подача автора (1-е лицо): СТРОГО НЕЙТРАЛЬНАЯ / БЕЗЛИЧНАЯ без родовых окончаний в прошедшем времени и кратких прилагательных! "
                "Используй настоящее время и нейтральные конструкции («есть опыт работы», «удалось выстроить», «могу подключиться», «фокусируюсь на», «с интересом обсужу»). "
                "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНЫ родовые маркеры «я готов / я готова», «буду рад / буду рада», «я работал / я работала»!"
            )
        else:
            lines.append(
                "- Грамматический род автора согласуй с резюме кандидата; если пол в резюме не указан явно, используй нейтральные формулировки в настоящем времени («могу подключиться», «фокусируюсь на», «есть опыт»)."
            )
        return "\n".join(lines)

    def _format_learning_rules_block(self, scope: str = "all", limit: int = 20) -> str:
        """Собирает компактный высокоприоритетный блок выученных правил пользователя (до limit шт.)."""
        if not self.learning_rules:
            return ""
        req_scope = str(scope or "all").strip().lower()
        picked: list[str] = []
        seen: set[str] = set()
        for r in self.learning_rules:
            if not bool(r.get("enabled", True)):
                continue
            r_scope = str(r.get("scope") or "all").strip().lower()
            if req_scope != "all" and r_scope not in (req_scope, "all"):
                continue
            txt = str(r.get("rule_text") or "").strip()
            if not txt:
                continue
            key = txt.lower()
            if key in seen:
                continue
            seen.add(key)
            picked.append(txt[:500])
            if len(picked) >= max(1, int(limit)):
                break
        if not picked:
            return ""
        lines = [
            "ВЫСОКОПРИОРИТЕТНЫЕ ПРАВИЛА ОБУЧЕНИЯ ОТ ПОЛЬЗОВАТЕЛЯ "
            "(ОБЯЗАТЕЛЬНО СОБЛЮДАТЬ — ИМЕЮТ ПРИОРИТЕТ НАД ОБЩИМИ ЭВРИСТИКАМИ):"
        ]
        for idx, item in enumerate(picked, start=1):
            lines.append(f"{idx}. {item}")
        return "\n".join(lines)

    def _format_languages_block(self) -> str:
        langs = self.profile.languages or {}
        if not langs:
            return ""
        lines = [
            "ЯЗЫКИ КАНДИДАТА (profile.languages — ЧЕСТНЫЙ УРОВЕНЬ; ЗАПРЕЩЕНО приписывать более высокий уровень "
            "в письмах и ОБЯЗАТЕЛЬНО штрафовать вакансии с обязательным требованием выше указанного уровня):"
        ]
        for code, level in langs.items():
            lines.append(f"- {code}: {level}")
        return "\n".join(lines)

    def _format_excluded_projects_block(self) -> str:
        banned = [str(x).strip() for x in (self.profile.excluded_projects_for_letters or []) if str(x).strip()]
        if not banned:
            return ""
        return (
            "ЗАПРЕЩЁННЫЕ ДЛЯ УПОМИНАНИЯ В ПИСЬМАХ ПРОЕКТЫ (excluded_projects_for_letters — "
            "СТРОГО ЗАПРЕЩЕНО называть, ссылаться или описывать в сопроводительном письме):\n"
            + ", ".join(banned)
        )

    def _format_non_target_roles_block(self) -> str:
        roles = [str(x).strip() for x in (self.profile.non_target_roles or []) if str(x).strip()]
        if not roles:
            return ""
        return (
            "НЕЦЕЛЕВЫЕ СМЕЖНЫЕ РОЛИ (non_target_roles — если 80% рабочих задач вакансии сводятся к этим ролям "
            "без практической разработки/сборки инструментов, ОБЯЗАТЕЛЬНО снижай балл на -15..-25, даже если в тексте есть "
            "слова AI-native / LLM / ИИ-агенты):\n"
            + "\n".join(f"- {r}" for r in roles)
        )

    def _strip_excluded_projects_from_text(self, text: str) -> str:
        """Удаляет блоки/строки с проектами из excluded_projects_for_letters перед подачей в генерацию письма."""
        banned = [str(x).strip().lower() for x in (self.profile.excluded_projects_for_letters or []) if str(x).strip()]
        if not banned or not text:
            return text
        blocks = text.split("\n\n")
        kept_blocks: list[str] = []
        for blk in blocks:
            blk_low = blk.lower()
            if any(b in blk_low for b in banned):
                kept_lines = [ln for ln in blk.splitlines() if not any(b in ln.lower() for b in banned)]
                if kept_lines:
                    kept_blocks.append("\n".join(kept_lines))
            else:
                kept_blocks.append(blk)
        return "\n\n".join(kept_blocks).strip()

    def _format_skill_tiers_block(self) -> str:
        """Форматирует Карту честности навыков (skill_tiers) — главный источник правды по уровням владения."""
        st = self.profile.skill_tiers
        if not st.is_populated():
            return ""
        lines: list[str] = [
            "КАРТА ЧЕСТНОСТИ НАВЫКОВ КАНДИДАТА (skill_tiers — ГЛАВНЫЙ ИСТОЧНИК ПРАВДЫ ДЛЯ «ЧЕСТНОЙ СВЕРКИ» И ПИСЕМ):"
        ]
        if st.hands_on_experience:
            lines.append(
                "1) РЕАЛЬНЫЙ БОЕВОЙ ОПЫТ РУКАМИ (hands_on_experience — можно уверенно подтверждать как личный практический опыт):\n"
                + "\n".join(f"- {x}" for x in st.hands_on_experience)
            )
        if st.ai_assisted_stack:
            lines.append(
                "2) СТЕК ЧЕРЕЗ ИИ-АГЕНТОВ / VIBE CODING (ai_assisted_stack — СТРОГО ЗАПРЕЩЕНО писать «уверенно владею», "
                "«сильная база», «проектирую архитектуру», «пишу с нуля руками» или «подтверждён уверенный опыт»! "
                "Подавать ИСКЛЮЧИТЕЛЬНО как: «собираю и довожу до запуска в связке с ИИ-агентами (Cursor, Claude Code, Antigravity), "
                "понимаю общую логику, проверяю руками и тестами»):\n"
                + ", ".join(st.ai_assisted_stack)
            )
        if st.hard_no_claims:
            lines.append(
                "3) СТРОГО ЗАПРЕЩЕНО ПРИПИСЫВАТЬ КАНДИДАТУ (hard_no_claims — если этого требует вакансия, "
                "ЧЕСТНО отмечай как пробел / границу опыта, НИКОГДА не заявляй наличие):\n"
                + "\n".join(f"- {x}" for x in st.hard_no_claims)
            )
        return "\n".join(lines)

    def _format_real_cases_block(self) -> str:
        cases = (self.profile.real_cases or "").strip()
        if not cases:
            return ""
        return (
            "БАНК РЕАЛЬНЫХ СЛУЧАЕВ И ОШИБОК ИИ-АГЕНТОВ (real_cases — ЕДИНСТВЕННЫЙ разрешённый источник примеров "
            "багов, сбоев и ошибок ИИ-агента для сопроводительного письма; придумывать любые другие истории, "
            "SQL-оконные функции, ночные скрипты FFmpeg или Raspberry Pi СТРОГО ЗАПРЕЩЕНО):\n"
            f"{cases}"
        )

    def _format_facts_block(
        self,
        *,
        omit_projects_brief: bool = False,
        omit_confirmed_skills: bool = False,
    ) -> str:
        """Форматирует структурированный паспорт фактов кандидата для промптов скоринга, писем и аудита."""
        f = self.profile.facts
        if not f.is_populated():
            return ""
        lines: list[str] = [
            "ПРОВЕРЕННЫЙ ПАСПОРТ ФАКТОВ КАНДИДАТА (источник истины — опираться строго на эти факты):"
        ]
        if f.confirmed_skills and not omit_confirmed_skills:
            lines.append(f"Подтверждённые навыки (confirmed_skills): {', '.join(f.confirmed_skills)}")
        if f.confirmed_domains:
            lines.append(f"Подтверждённые направления (confirmed_domains): {', '.join(f.confirmed_domains)}")
        if f.experience_breakdown:
            lines.append("Честная раскладка стажа (experience_breakdown):")
            for item in f.experience_breakdown:
                lines.append(f"- {item}")
        if f.projects_brief and not omit_projects_brief:
            banned = [str(x).strip().lower() for x in (self.profile.excluded_projects_for_letters or []) if str(x).strip()]
            briefs = [
                item
                for item in f.projects_brief
                if not (omit_confirmed_skills and banned and any(b in item.lower() for b in banned))
            ]
            if briefs:
                lines.append("Реальные проекты (projects_brief):")
                for item in briefs:
                    lines.append(f"- {item}")
        if f.not_claimed_domains:
            lines.append(
                "Границы опыта — НЕ приписывать кандидату (not_claimed_domains — отсутствует в резюме):"
            )
            for item in f.not_claimed_domains:
                lines.append(f"- {item}")
        return "\n".join(lines) if len(lines) > 1 else ""

    def _format_projects_bank_block(self, *, strict_source_only: bool = False) -> str:
        bank = (self.profile.projects_bank or "").strip()
        if strict_source_only:
            bank = self._strip_excluded_projects_from_text(bank)
        if not bank:
            return ""
        strict_note = (
            " В сопроводительном письме описания проектов берутся ИСКЛЮЧИТЕЛЬНО из этого блока `projects_bank` — "
            "НЕ тащи технические детали, узкий жаргон или числа тестов из сырого резюме."
            if strict_source_only
            else ""
        )
        return (
            "БАЗА ПРОЕКТОВ И КЕЙСОВ ДЛЯ АДРЕСНОГО ПОДБОРА В ОТКЛИК "
            "(projects_bank — выбирай 2–3 самых релевантных под конкретную вакансию и ЧЕСТНО сохраняй статус проекта: "
            f"реальное рабочее внедрение vs портфолийный/личный проект.{strict_note}):\n"
            f"{bank}"
        )

    @staticmethod
    def _clean_bio_for_phase2_letter(bio: str, *, has_projects_bank: bool, has_skill_tiers: bool) -> str:
        """Оставляет в bio только общие факты биографии и реального опыта, убирая сырую тех-портянку и жаргон."""
        raw = (bio or "").strip()
        if not raw:
            return ""
        kept_lines: list[str] = []
        skip_section = False
        for line in raw.splitlines():
            stripped = line.strip()
            low = stripped.lower()
            # Если в bio есть отдельные секции сырых проектов/навыков, а у нас есть чистый projects_bank / skill_tiers — пропускаем их
            if has_projects_bank and low.startswith(("ключевые проекты", "проекты:", "pet-проекты", "портфолийные проекты")):
                skip_section = True
                continue
            if has_skill_tiers and low.startswith(("ключевые навыки", "технический стек", "стек технологий")):
                skip_section = True
                continue
            if skip_section and stripped.endswith(":") and len(stripped) < 60:
                skip_section = False
            if skip_section:
                continue
            if any(
                bad in low
                for bad in ("sqlite wal", "playwright e2e", "vitest", "sse-стриминг", "66-модульный", "htmx", "react 19")
            ):
                continue
            kept_lines.append(line)
        cleaned = "\n".join(kept_lines).strip()
        return cleaned or raw

    def _format_profile_block(self, *, for_phase2_letter: bool = False) -> str:
        p = self.profile
        has_tiers = p.skill_tiers.is_populated()
        has_bank = bool((p.projects_bank or "").strip())
        parts: list[str] = [f"ПРОФИЛЬ КАНДИДАТА ({p.name}):"]
        if p.bio:
            bio_text = (
                self._clean_bio_for_phase2_letter(p.bio, has_projects_bank=has_bank, has_skill_tiers=has_tiers)
                if for_phase2_letter
                else p.bio.strip()
            )
            if bio_text:
                parts.append(bio_text)
        tiers_block = self._format_skill_tiers_block()
        if tiers_block:
            parts.append(tiers_block)
        projects_block = self._format_projects_bank_block(strict_source_only=for_phase2_letter)
        facts_block = self._format_facts_block(
            omit_projects_brief=has_bank,
            omit_confirmed_skills=(for_phase2_letter and has_tiers),
        )
        if facts_block:
            parts.append(facts_block)
        if projects_block:
            parts.append(projects_block)
        cases_block = self._format_real_cases_block()
        if cases_block:
            parts.append(cases_block)
        if p.must_have:
            parts.append("КРИТИЧЕСКИ ВАЖНО (must-have):\n" + "\n".join(f"- {x}" for x in p.must_have))
        if p.nice_to_have:
            parts.append("ЖЕЛАТЕЛЬНЫЕ ПЛЮСЫ (nice-to-have):\n" + "\n".join(f"- {x}" for x in p.nice_to_have))
        if p.deal_breakers:
            parts.append(
                "ЖЁСТКИЕ СТОП-ФАКТОРЫ (если совпало прямое нарушение — ставь оценку <= 35):\n"
                + "\n".join(f"- {x}" for x in p.deal_breakers)
            )
        langs_block = self._format_languages_block()
        if langs_block:
            parts.append(langs_block)
        non_target_block = self._format_non_target_roles_block()
        if non_target_block:
            parts.append(non_target_block)
        if for_phase2_letter:
            excl_block = self._format_excluded_projects_block()
            if excl_block:
                parts.append(excl_block)
        profile_meta_lines: list[str] = []
        if p.email.strip():
            profile_meta_lines.append(f"- Email: {p.email.strip()}")
        else:
            profile_meta_lines.append("- Email: НЕ УКАЗАН В ПРОФИЛЕ (если вакансия просит почту — ставь строго [УКАЗАТЬ_EMAIL], выдумывать адрес ЗАПРЕЩЕНО!)")
        if p.portfolio_url.strip():
            profile_meta_lines.append(f"- Портфолио / GitHub: {p.portfolio_url.strip()}")
        if p.telegram_contact.strip():
            profile_meta_lines.append(f"- Контакт Telegram: {p.telegram_contact.strip()}")
        if p.whatsapp_contact.strip():
            profile_meta_lines.append(
                f"- Контакт WhatsApp / телефон (вставлять в письмо ТОЛЬКО если работодатель прямо попросил номер телефона или WhatsApp): {p.whatsapp_contact.strip()}"
            )
        if p.salary_expectation.strip():
            profile_meta_lines.append(
                f"- Ориентир по ЗП (НИКОГДА не вставлять в письмо, если работодатель прямо не просил указать зарплатные ожидания; и никогда не занижать ниже вилки вакансии): {p.salary_expectation.strip()}"
            )
        if profile_meta_lines:
            parts.append(
                "КОНТАКТНЫЕ ДАННЫЕ И ОРИЕНТИРЫ ПРОФИЛЯ (использовать в отклике точно как указано, без выдумывания):\n"
                + "\n".join(profile_meta_lines)
            )
        if p.honesty_rules.strip():
            parts.append(
                "ПРАВИЛА ЧЕСТНОСТИ И ОГРАНИЧЕНИЯ ПО ТОНУ (ОБЯЗАТЕЛЬНО СОБЛЮДАТЬ):\n"
                f"{p.honesty_rules.strip()}"
            )
        if p.custom_instructions.strip():
            parts.append(
                "Жёсткие личные ограничения и пожелания кандидата:\n"
                f"{p.custom_instructions.strip()}\n"
                "ИНСТРУКЦИЯ ПО РАЗДЕЛЕНИЮ ЖЁСТКИХ ЗАПРЕТОВ И МЯГКИХ ПРЕДПОЧТЕНИЙ:\n"
                "- Прямые запреты (холодные звонки, продажи, обзвон клиентов, массовая голосовая техподдержка, программирование внутри 1С) — это ЖЁСТКИЕ стоп-факторы: снижай score до <= 30 и указывай в red_flags и cons.\n"
                "- Мягкие предпочтения (например: «предпочтительно ГПХ / самозанятость, но рассматриваю и другие варианты удалёнки») НЕ являются стоп-факторами: НЕ снижай балл нормальным удалённым вакансиям с оформлением по ТК РФ или без указания типа договора.\n"
                "- Обычное рабочее общение с командой, тимлидом, руководителем или внутренними заказчиками НЕ нарушает запрет «без звонков и продаж» — за него ЗАПРЕЩЕНО штрафовать."
            )
        fb_block = self._format_feedback_block()
        if fb_block:
            parts.append(fb_block)
        return "\n\n".join(parts)

    def _format_feedback_block(self) -> str:
        positive = self.feedback_examples.get("positive") or self.feedback_examples.get("liked") or []
        negative = self.feedback_examples.get("negative") or self.feedback_examples.get("disliked") or []
        if not positive and not negative:
            return ""
        lines = ["Калибровка по прошлым решениям кандидата:"]
        if positive:
            lines.append("Понравились / кандидат откликнулся (ориентир высокого совпадения):")
            for item in positive[:5]:
                title = str(item.get("title") or "").strip()
                company = str(item.get("company") or "").strip()
                lines.append(f"- {title} | {company}")
        if negative:
            lines.append(
                "Помечены кандидатом как МИМО (резко снижай балл <= 30 похожим вакансиям и указывай причину в red_flags):"
            )
            for item in negative[:8]:
                title = str(item.get("title") or "").strip()
                company = str(item.get("company") or "").strip()
                reason = str(item.get("feedback_reason") or item.get("user_notes") or "не подходит").strip()
                lines.append(f"- {title} | {company} | {reason}")
        return "\n".join(lines)

    def build_batch_scoring_system_prompt(self) -> str:
        lang_hint = "на русском языке" if self._effective_language() == "ru" else "in English"
        red_flags_line = (
            '      "red_flags": "красные флаги из описания (тестовое на неделю, нет вилки, овертаймы, агентство) или пустая строка (до 140 символов)"'
            if self.profile.scoring.extract_red_flags
            else '      "red_flags": ""'
        )
        custom_instr_rule = ""
        if self.profile.custom_instructions.strip():
            custom_instr_rule = (
                "\n\nЖёсткие личные ограничения и пожелания кандидата:\n"
                f"{self.profile.custom_instructions.strip()}\n"
                "Правила применения:\n"
                "- Штрафуй (score <= 30 + запись в red_flags и cons) ТОЛЬКО за прямое нарушение жёстких запретов: "
                "холодные звонки, продажи, обзвон базы, массовую голосовую техподдержку на телефоне, разработку внутри 1С (если запрещено).\n"
                "- НЕ занижай балл за обычное рабочее общение с командой, руководителем или внутренними заказчиками.\n"
                "- Разделяй жёсткие запреты и мягкие предпочтения: если кандидат предпочитает ГПХ/самозанятость, "
                "НЕ снижай балл удалённым вакансиям с ТК РФ или без указанного типа оформления."
            )
        learning_block = self._format_learning_rules_block(scope="scoring", limit=20)
        learning_extra = f"\n\n{learning_block}" if learning_block else ""
        return (
            "Ты — беспристрастный технический рекрутер и карьерный аналитик.\n"
            f"Оцени каждую вакансию из переданного списка по профилю кандидата. Все текстовые поля пиши {lang_hint}.\n\n"
            "Верни СТРОГО валидный JSON-объект следующей структуры:\n"
            "{\n"
            '  "items": [\n'
            "    {\n"
            '      "item_id": "строковый ID вакансии из входного списка",\n'
            '      "score": 0,\n'
            '      "summary": "1-2 коротких предложения: суть роли и реальный стек (до 240 символов)",\n'
            '      "pros": "ТОЛЬКО реальные совпадения с confirmed_skills / confirmed_domains / projects_bank кандидата (до 180 символов)",\n'
            '      "cons": "ТОЛЬКО реальные пробелы/риски, явно присутствующие в тексте вакансии (до 180 символов)",\n'
            f"{red_flags_line}\n"
            "    }\n"
            "  ]\n"
            "}\n\n"
            "Шкала оценки score (0..100):\n"
            "- 90-100: почти идеальное попадание по стеку, задачам, уровню и формату БЕЗ обязательных пробелов (must-have).\n"
            "- 80-89: сильное попадание по задачам и условиям, но есть 1-2 дотягиваемых пробела.\n"
            "- 60-79: хорошее/смежное совпадение, стоит рассмотреть.\n"
            "- 36-59: частичное совпадение, заметные пробелы по требованиям.\n"
            "- 0-35: не подходит или сработал хотя бы один жёсткий стоп-фактор (deal_breakers) или личное ограничение из профиля.\n\n"
            "КРИТИЧНЫЕ УНИВЕРСАЛЬНЫЕ ПРАВИЛА ШТРАФОВАНИЯ И ЗАЗЕМЛЕНИЯ v12 (ANTI-HALLUCINATION):\n"
            "1. ДЕТЕКТОР ФЕЙКОВОЙ УДАЛЁНКИ (ANTI-BAIT-AND-SWITCH): ВСЕГДА проверяй реальный формат работы в полном тексте описания, "
            "а не верь тегу «Удалённо» в шапке. Если кандидат ищет удалённую работу (remote_only), а в тексте явно написано «офис 5/2», "
            "«гибрид N дня в неделю» или обязательное посещение офиса без 100% удалёнки — ОБЯЗАТЕЛЬНО выноси «Фейковая удалёнка» в `red_flags` и жёстко снижай score строго ниже 30 (< 30)!\n"
            "2. ДЕТЕКТОР ПУСТЫШЕК, АРХИВОВ И СПАМ-ВОРОНОК: если описание вакансии пустое, состоит из 1-2 строк заголовка, содержит пометку «архив» / «вакансия закрыта» "
            "или представляет собой кликбейтную спам-воронку курсов / пустой кликбейтный заголовок без описания задач и продукта (вроде «Без опыта, начальный или продвинутый уровень» с аномальной вилкой) — "
            "ОБЯЗАТЕЛЬНО режь score ниже 20 (< 20) и выноси причину в `red_flags`!\n"
            "3. ДЕТЕКТОР ФРИЛАНСА БЕЗ ОКЛАДА И ЗАРПЛАТНОГО КЛИКБЕЙТА: если профиль ищет постоянную работу (не разовую подработку), штрафуй разовые услуги от безымянных ИП/частников "
            "без оклада («оплата за услугу / проект», постоплата «после демонстрации», 0 отзывов) и зарплатный кликбейт (в шапке 60-150к, в тексте стипендия 30к до вычета), вынося это в `cons` и `red_flags`.\n"
            "4. УМНЫЙ ЯЗЫКОВОЙ ФИЛЬТР БЕЗ ЛОЖНЫХ СРАБАТЫВАНИЙ: НЕ применяй жёсткий штраф и НЕ выноси в `red_flags` просто голый тег/навык «Английский язык» "
            "без указания уровня (`B2`, `C1`, `свободный устный`, `встречи с зарубежными клиентами`, `беглое чтение без переводчика`). "
            "Штрафуй на -15..-20 баллов и выноси в `red_flags`/`cons` ТОЛЬКО за явные жёсткие языковые требования в тексте, реально превышающие `profile.languages`!\n"
            "5. ШТРАФ ЗА МИМИКРИРУЮЩИЕ НЕЦЕЛЕВЫЕ РОЛИ (`non_target_roles`): наличие модных слов `AI-native`, `LLM`, `RAG`, `ИИ-агенты` "
            "НЕ ДОЛЖНО вытягивать до 80-85+ баллов вакансию чистого системного/бизнес-аналитика (написание ТЗ, спецификаций, Acceptance Criteria), "
            "документатора, ручного QA без автоматизации или классического PM/проджект-координатора без практической сборки кода/инструментов. "
            "Оценивай реальную суть задач (80% рабочего времени из раздела «Что предстоит делать»); при совпадении с `non_target_roles` снижай балл на -15..-25.\n"
            "6. ЧИСТОТА АУДИТА И СТРОГОЕ ЗАЗЕМЛЕНИЕ (ANTI-HALLUCINATION): в `cons` и `red_flags` РАЗРЕШЕНО писать ТОЛЬКО реальные риски и требования, ЯВНО присутствующие в тексте вакансии. "
            "ЗАПРЕЩЕНО записывать в `red_flags` обычное описание целевых задач вакансии и КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО додумывать «сложные архитектурные паттерны», «highload», «микросервисы» и т.п., если этого нет в тексте!\n\n"
            "Фактическая точность и изоляция фактов кандидата от текста вакансии:\n"
            "- Главный источник правды — «Карта честности навыков кандидата» (`skill_tiers`: `hands_on_experience`, `ai_assisted_stack`, `hard_no_claims`) и «Проверенный паспорт фактов кандидата» (`projects_bank`, `experience_breakdown`).\n"
            "- Навыки из `ai_assisted_stack` (Python, FastAPI, TypeScript, React, Node.js и др.) НЕЛЬЗЯ называть «уверенным самостоятельным коммерческим опытом» — это стек, который кандидат собирает и отлаживает через ИИ-агентов с ручной проверкой.\n"
            "- В поле pros ЗАПРЕЩЕНО вписывать инструменты из вакансии, если их нет в `skill_tiers` / `confirmed_skills` / профиле кандидата; "
            "и наоборот — ЗАПРЕЩЕНО писать в cons, что навык (например Cursor, Claude Code, FastAPI, Playwright) отсутствует полностью, если он явно указан в `skill_tiers` / `confirmed_skills`!\n"
            "- Не переноси формулировки из профиля кандидата (например, «локальные AI») на требования компании, если сама компания этого не писала.\n"
            "- Не склеивай общий стаж в ИТ с коммерческим опытом разработки и не приписывай кандидату домены из `hard_no_claims` / `not_claimed_domains`.\n\n"
            "Чёткое разделение коммуникаций и реальных рисков (без паранойи):\n"
            "- Чётко разделяй обычное внутреннее рабочее взаимодействие с командой, тимлидом, руководителем или внутренними заказчиками (НЕ штрафовать и НЕ выносить в `red_flags`) "
            "и внешнее клиентское сопровождение / холодные продажи / обзвон / презентации на камеру / массовую голосовую техподдержку / микроменеджмент (трекеры экрана, отчёты каждый час) — это чётко выносить в `red_flags` и штрафовать (<= 30), если у профиля стоит соответствующее ограничение.\n"
            "- ЗАПРЕЩЕНО занижать оценку нормальным удалённым вакансиям с ТК РФ или без указания типа договора, если ГПХ/самозанятость указаны как мягкое предпочтение."
            f"{custom_instr_rule}"
            f"{learning_extra}\n\n"
            "Обязательно верни ровно по одной записи в массиве items для КАЖДОГО входного item_id без пропусков."
        )

    def format_golden_letters_block(
        self,
        target_vacancy: Vacancy | dict[str, Any] | None = None,
        *,
        top_k: int = 2,
    ) -> str:
        """Собирает 1–2 наиболее похожих эталонных письма пользователя для Фазы 2."""
        if not self.letter_examples:
            return ""
        if target_vacancy is not None:
            picked = find_similar_letter_examples(target_vacancy, self.letter_examples, top_k=top_k)
        else:
            picked = [
                ex for ex in self.letter_examples
                if isinstance(ex, dict) and str(ex.get("golden_letter") or "").strip()
            ][: max(1, int(top_k))]
        if not picked:
            return ""

        lines: list[str] = [
            "ЭТАЛОННЫЕ ПРИМЕРЫ ЖИВОГО СТИЛЯ И ЧЕСТНОЙ ПОДАЧИ ПОЛЬЗОВАТЕЛЯ "
            "(НЕ копируй чужие компании/детали, бери структуру, тон и уровень честности):"
        ]
        for idx, ex in enumerate(picked, start=1):
            v_title = str(ex.get("vacancy_title") or "Вакансия").strip()
            v_comp = str(ex.get("company") or "").strip()
            comp_part = f" ({v_comp})" if v_comp else ""
            lesson = str(ex.get("learned_summary") or "").strip()
            lesson_part = f"\nКлючевой урок из этого эталона: {lesson}" if lesson else ""
            golden_txt = str(ex.get("golden_letter") or "").strip()[:2200]
            lines.append(
                f"Эталон пользователя #{idx} — под роль «{v_title}»{comp_part}:{lesson_part}\n---\n{golden_txt}\n---"
            )
        return "\n\n".join(lines)

    def build_batch_scoring_user_prompt(self, indexed_vacancies: list[tuple[str, Vacancy]]) -> str:
        blocks: list[str] = [self._format_profile_block(), "СПИСОК ВАКАНСИЙ ДЛЯ ОЦЕНКИ:"]
        for item_id, vac in indexed_vacancies:
            similar_block = ""
            if self.decided_vacancies:
                similar_items = find_similar_feedback_vacancies(vac, self.decided_vacancies, top_k=3)
                if similar_items:
                    similar_block = f"\n\n{format_similar_feedback_for_prompt(similar_items)}"
            blocks.append(
                f"--- ITEM_ID: {item_id} ---\n"
                f"Источник: {vac.source}\n"
                f"Название: {vac.title}\n"
                f"Компания: {vac.company}\n"
                f"Зарплата: {vac.salary}\n"
                f"Формат/локация: {vac.location}\n"
                f"Описание:\n{vac.description[:2500]}"
                f"{similar_block}"
            )
        return "\n\n".join(blocks)

    def _build_letter_rules_block(self, cover_letter_key: str, style_override: str = "") -> str:
        """Общий блок жёстких правил написания живого, адресного и честного письма (800–1600 символов) с few-shot."""
        p = self.profile
        style_line = style_override.strip() or p.letter_style
        constraints = (
            "\n".join(f"- {c}" for c in p.letter_constraints)
            if p.letter_constraints
            else "- Без канцелярита, ИИ-штампов, выдуманного коммерческого продакшна и пафоса."
        )
        honesty_extra = (
            f"\nИндивидуальные правила честности кандидата (СТРОГО СОБЛЮДАТЬ):\n{p.honesty_rules.strip()}\n"
            if p.honesty_rules.strip()
            else ""
        )
        contact_lines: list[str] = []
        if p.email.strip():
            contact_lines.append(f"- Email для связи (использовать СТРОГО этот адрес, без изменений и выдумывания): {p.email.strip()}")
        else:
            contact_lines.append("- Email: НЕ ЗАДАН В ПРОФИЛЕ — если вакансия просит указать почту, вставь строго заглушку [УКАЗАТЬ_EMAIL] (выдумывать email ЗАПРЕЩЕНО!)")
        if p.portfolio_url.strip():
            contact_lines.append(f"- Ссылка на портфолио / проекты: {p.portfolio_url.strip()}")
        if p.telegram_contact.strip():
            contact_lines.append(f"- Контакт Telegram для связи: {p.telegram_contact.strip()}")
        if p.whatsapp_contact.strip():
            contact_lines.append(
                f"- Контакт WhatsApp / телефон (СТРОГО НЕ ВСТАВЛЯТЬ по умолчанию! Указывать ТОЛЬКО если работодатель прямо попросил номер телефона или WhatsApp в тексте вакансии): {p.whatsapp_contact.strip()}"
            )
        if p.salary_expectation.strip():
            contact_lines.append(
                f"- Ориентир по ЗП (СТРОГО НЕ ВСТАВЛЯТЬ по умолчанию! Указывать ТОЛЬКО если работодатель прямо попросил зарплатные ожидания в тексте или чек-листе, и никогда не занижать ниже вилки вакансии): {p.salary_expectation.strip()}"
            )
        contacts_hint = (
            "\nКонтактные данные и ориентиры кандидата (подставлять ТОЛЬКО эти точные значения; КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО выдумывать email, телефоны, ссылки или кириллические адреса!):\n"
            + "\n".join(contact_lines)
            + "\n"
        )
        langs_hint = ""
        if p.languages:
            langs_str = "; ".join(f"{k}: {v}" for k, v in p.languages.items())
            langs_hint = (
                f"\nУровень языков кандидата (`profile.languages`): {langs_str}.\n"
                "- ЗАПРЕЩЕНО приписывать в письме свободное владение языком / чтение техдокументации без переводчика / C1, "
                "если в `profile.languages` указан более низкий уровень!\n"
            )
        banned_hint = ""
        banned_list = [str(x).strip() for x in (p.excluded_projects_for_letters or []) if str(x).strip()]
        if banned_list:
            banned_hint = (
                f"\nЖЁСТКИЙ БАН-ЛИСТ ПРОЕКТОВ ДЛЯ ПИСЕМ (`excluded_projects_for_letters`): {', '.join(banned_list)}.\n"
                "- КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО упоминать, называть или пересказывать любой из этих проектов в сопроводительном письме!\n"
            )
        eff_lang = self._effective_language()
        eff_gm = self._effective_gender_mode()
        gender_lang_block = self._build_gender_and_language_directive()
        few_shot_block = _select_cover_letter_few_shot(eff_gm, eff_lang)
        greeting_hint = '"Hello!"' if eff_lang == "en" else "«Здравствуйте!»"
        return (
            f"ПРАВИЛА ГЕНЕРАЦИИ СОПРОВОДИТЕЛЬНОГО ПИСЬМА ({cover_letter_key}):\n\n"
            f"{gender_lang_block}\n\n"
            "1. ОБЪЁМ, ЖИВАЯ ПУНКТУАЦИЯ (ANTI-AI-MARKER) И СТРУКТУРИРОВАННОЕ ФОРМАТИРОВАНИЕ:\n"
            "- Никаких куцых отписок в 3 слипшихся предложения! Целевой объём письма: **800-1600 символов**.\n"
            "- ОБЯЗАТЕЛЬНО разбивай текст на логические абзацы через двойной перенос строки (`\\n\\n` внутри JSON-строки) и оформляй перечень проектов/ответов читаемым списком (`- ` или `1. 2. 3.`).\n"
            "- СТРОГИЙ ЗАПРЕТ НА ДЛИННЫЕ И СРЕДНИЕ ТИРЕ (`—`, `–`): НИКОГДА не используй в тексте письма символы длинного тире `—` и среднего тире `–` (это главный ИИ-маркер!). Вместо них используй обычный дефис `-`, двоеточие `:`, запятую или короткие предложения.\n"
            "- ГИГИЕНА КОНТАКТОВ, ЗАРПЛАТЫ И ССЫЛОК:\n"
            "  * НИКОГДА не добавляй в письмо желаемую зарплату или финансовые ожидания, если работодатель прямо не просил указать их в тексте или чек-листе (а если просил - никогда не занижай их ниже вилки вакансии).\n"
            "  * НИКОГДА не вставляй номер телефона или WhatsApp в контакты письма, если работодатель прямо не просил телефон. По умолчанию в контактах оставляй ТОЛЬКО Email, Telegram и ссылку на портфолио.\n"
            "  * НИКОГДА не выдумывай прямые URL на отдельные репозитории или проекты (например, `github.com/user/fake-repo`), которых нет буквально в профиле/резюме кандидата - используй ТОЛЬКО точные ссылки из профиля и `projects_bank`.\n"
            "  * ЗАПРЕЩЕНО обещать в письме нереалистичные сроки («соберу за 1 день») или выдавать пет-проект за готовое коммерческое решение, если в сверке указан пробел по этому функционалу.\n\n"
            "2. Обязательное выполнение application_requirements в письме, ЗАПРЕТ ВЫДУМЫВАТЬ КОНТАКТЫ и правило «БЕЗ ИИ» (ОСОБЕННО ПРОВЕРЬ КОНЕЦ ОПИСАНИЯ!):\n"
            "- СНАЧАЛА внимательно просканируй ВЕСЬ текст вакансии до последней строчки на наличие: кодовых слов/фраз («начните отклик со слова...»), нумерованных вопросов к кандидату, блока «Что прислать в отклике» и финальных просьб (например: «укажите электронную почту в отклике», «обязательно укажи свой телеграмм», «напиши, почему тебя заинтересовала данная позиция», «покажи 1-3 собственных проекта», «укажи ожидания по ЗП», «напишите сами, без ИИ»).\n"
            f"- Если найдено хотя бы одно такое условие или вопрос - ОБЯЗАТЕЛЬНО поставь `has_apply_checklist: true`, перечисли все найденные требования в `application_requirements` и `{cover_letter_key}` ОБЯЗАН выполнить КАЖДОЕ условие из application_requirements явно, полно и по порядку (подтягивая ТОЛЬКО реальные `email`, `telegram_contact`, `whatsapp_contact`, `portfolio_url` и `salary_expectation` из профиля).\n"
            "- ЗАПРЕТ ВЫДУМЫВАТЬ КОНТАКТЫ И ЯЗЫКИ: категорически запрещено выдумывать email (тем более с кириллицей!), телефоны, ссылки или уровень языка. Если `profile.email` пуст, а вакансия просит указать почту - вставь строго `[УКАЗАТЬ_EMAIL]`.\n"
            "- ЖЁСТКОЕ ПРАВИЛО ЗАГЛУШКИ ДЛЯ «БЕЗ ИИ» И ЛИЧНЫХ ВОПРОСОВ: если в вакансии есть личный вопрос (хобби, мотивация от руки, жизненная история) ИЛИ явное требование «напишите сами, без ИИ» / «ответьте без ИИ» - "
            "КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО выдумывать сказку или фальшивый рассказ от лица кандидата! Вместо ответа на этот пункт ОБЯЗАТЕЛЬНО вставь прямо в текст письма явную заглушку:\n"
            "  `[НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя - <суть вопроса>]`\n"
            "  и продублируй напоминание заполнить этот пункт от руки в `application_requirements`.\n\n"
            "3. АДРЕСНЫЙ ПОДБОР ПРОЕКТОВ ТОЛЬКО ИЗ РАЗРЕШЁННОГО `projects_bank` И РЕАЛЬНЫХ СЛУЧАЕВ ТОЛЬКО ИЗ `real_cases`:\n"
            "- Описания проектов для письма бери ИСКЛЮЧИТЕЛЬНО из блока `projects_bank` (2-3 самых релевантных под конкретные задачи вакансии), полностью исключая проекты из `excluded_projects_for_letters`, простым человеческим языком через решённую практическую задачу и с честным указанием статуса (реальное рабочее внедрение vs портфолийный/личный проект).\n"
            "- Для вопросов про баги, сбои или случаи, когда ИИ-агент ошибся, используй ИСКЛЮЧИТЕЛЬНО факты из блока `real_cases` (если подходящего факта в `real_cases` нет - вставь заглушку `[НАПИСАТЬ ОТ РУКИ: ...]`). ЗАПРЕЩЕНО выдумывать технические истории про SQL-оконные функции, ночные скрипты FFmpeg, Raspberry Pi и любые несуществующие баги!\n"
            "- Если в вакансии НЕТ жёсткого нумерованного списка вопросов, строй письмо живо и естественно по 4 блокам (разделённым `\\n\\n`):\n"
            f"  1) {greeting_hint} (или кодовое слово + приветствие, если требуется кодовое слово).\n"
            "  2) 1-2 конкретных живых предложения, почему зацепила именно эта вакансия / продукт компании (с привязкой к реальным деталям и задачам из описания, а не общими словами).\n"
            "  3) Список из 2-3 самых подходящих РАЗРЕШЁННЫХ проектов из `projects_bank` с честным указанием их статуса (рабочее внедрение vs собственный/портфолийный проект) и конкретной решённой задачей.\n"
            "  4) Закрытие финальных просьб из описания (email / почему интересна позиция / формат / ожидания, ТОЛЬКО если спрашивали) + реальные контакты из профиля (по умолчанию ТОЛЬКО непустые `email`, `portfolio_url`, `telegram_contact`; телефон/WhatsApp добавлять ТОЛЬКО по прямому запросу работодателя).\n\n"
            "4. Строгая фактическая точность (анти-галлюцинации), КАРТА ЧЕСТНОСТИ (`skill_tiers`), АНТИ-ПАФОС, ЧИСТЫЙ ЯЗЫК И БАН ШТАМПОВ:\n"
            f"- СНАЧАЛА выбери 2-4 реальных факта/проекта из `projects_bank` / `real_cases` / `skill_tiers` в `grounded_facts_used`, ЗАТЕМ пиши `{cover_letter_key}`.\n"
            "- ЖЁСТКО СОБЛЮДАЙ `skill_tiers`:\n"
            "  * Из `hands_on_experience` можно спокойно подтверждать реальный практический опыт руками.\n"
            "  * Всё из `ai_assisted_stack` подавай ТОЛЬКО честно: «собираю и довожу до запуска в связке с ИИ-агентами, понимаю общую логику, проверяю руками и тестами».\n"
            "  * КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНЫ роли и фразы: «архитектор», «проектирую архитектуру», «проектировал я сам», «гарант качества», «код-ревьюер», «сильная база», «уверенно владею TypeScript / React / Next / Python / FastAPI / Node», «в совершенстве», «коммерческий опыт разработки», «пишу с нуля руками».\n"
            "  * Всё из `hard_no_claims` НИКОГДА не приписывай кандидату - если вакансия этого требует, лучше честно и спокойно обозначить реальную границу опыта.\n"
            "- ЗАПРЕЩЁННЫЙ ЖАРГОН И ТОЧНОСТЬ НАПИСАНИЯ: название `Antigravity` пиши СТРОГО как `Antigravity` (ЗАПРЕЩЕНО `Antigraded`). Запрещено использовать в письме узкий жаргон и мусорные цифры из старых резюме: `SQLite WAL`, `Playwright E2E`, `Vitest`, `SSE-стриминг`, `66-модульный`, `HTMX`, `React 19`, `оконными функциями`. Следи за чистотой языка (не допускай опечаток вроде «со стеклом» вместо «со стеком»).\n"
            "- ЗАПРЕЩЕНО придумывать коммерческий enterprise-продакшн для портфолийных проектов. ЗАПРЕЩЕНО приписывать кандидату опыт из `not_claimed_domains` или выдумывать технологии, которых нет в `skill_tiers` / `projects_bank`. В `reality_check` не переноси слова «локальные AI» из профиля кандидата на требования компании, если компания этого не писала.\n"
            "- ЖЁСТКИЙ БАН НА КАНЦЕЛЯРИТ, ПАФОСНЫЕ МЕТАФОРЫ И ШТАМПЫ (ни одной из этих фраз в письме быть НЕ ДОЛЖНО): "
            "«на самом гребне волны», «на гребне волны», «на острие технологий», «в авангарде», «квантовый скачок», «синергия», «идеальный мэтч», «полностью соответствует моей ДНК», "
            "«быстро итерировать функционал», «разбираться в логике новых систем», «доводить идеи до работающего результата», "
            "«концепция мне близка», «готов подключиться к задачам», «высокий уровень», «быстро обучаюсь», "
            "«Готов взять на себя», «накопил сильный опыт», «Готов усилить вашу команду», «буду рад внести вклад», «меня заинтересовала ваша вакансия».\n"
            f"{contacts_hint}"
            f"{langs_hint}"
            f"{banned_hint}"
            f"{honesty_extra}"
            f"Целевой стиль письма: {style_line}\n"
            f"Дополнительные ограничения:\n{constraints}\n\n"
            f"{few_shot_block}"
        )

    def build_precheck_enrich_system_prompt(
        self,
        *,
        cover_letter_key: str = "cover_letter",
        include_ats_gaps: bool = True,
        include_cover_letter: bool = True,
    ) -> str:
        """Объединённый промпт глубокой предпроверки (риск-аудита) + рубрикатора + пробелов + (опционально) честного письма."""
        p = self.profile
        lang_hint = "на русском языке" if self._effective_language() == "ru" else "in English"
        ats_json_line = (
            '  "ats_gaps": "краткая строка реальных пробелов (только отсутствующие в confirmed_skills требования) в формате '
            '«В вакансии требуют, но нет в профиле (уточнить/подготовить к собесу): ...» или пустая строка (до 240 символов)",\n'
            if include_ats_gaps
            else ""
        )
        ats_rules_block = (
            "\nРазделение пробелов (must_have_gaps / nice_to_have_gaps) и честный diff для ats_gaps:\n"
            "- Сравни требования вакансии со списком confirmed_skills, confirmed_domains и projects_bank кандидата.\n"
            "- В must_have_gaps включи ТОЛЬКО обязательные требования из разделов «Требования» / «Что важно», которых реально НЕТ в confirmed_skills / профиле.\n"
            "- В nice_to_have_gaps включи ТОЛЬКО опциональные технологии из «Будет плюсом», которых нет в профиле.\n"
            "- Категорически ЗАПРЕЩЕНО включать в must_have_gaps, nice_to_have_gaps, honest_fit (как пробел) или ats_gaps навыки и AI-среды (например Cursor, Claude Code, Codex, Antigravity, Vibe Coding, FastAPI, Pydantic, Playwright, Docker), если они УЖЕ присутствуют в confirmed_skills кандидата!\n"
            "- В ats_gaps укажи компактную сводку реальных пробелов либо пустую строку \"\", если значимых пробелов нет.\n"
            if include_ats_gaps
            else ""
        )
        custom_risk_hint = (
            f"\nЛичные ограничения кандидата (проверь на прямые нарушения):\n{p.custom_instructions.strip()}\n"
            if p.custom_instructions.strip()
            else ""
        )
        letter_rules = self._build_letter_rules_block(cover_letter_key=cover_letter_key) if include_cover_letter else ""
        learning_scope = "all" if include_cover_letter else "audit"
        learning_block = self._format_learning_rules_block(scope=learning_scope, limit=20)
        learning_extra = f"\n\n{learning_block}\n" if learning_block else ""
        letter_task_tail = (
            f"и напиши структурированное живое сопроводительное письмо (800–1600 символов с абзацами \\n\\n) {lang_hint}."
            if include_cover_letter
            else (
                f"и подготовь честный разбор {lang_hint}. Сопроводительное письмо НЕ генерируй — "
                f"оставь поле `{cover_letter_key}` строго пустой строкой \"\" (для вакансии требуется анкета работодателя или авто-письмо отключено)."
            )
        )
        letter_json_line = (
            f'  "{cover_letter_key}": "живое, честное, структурированное письмо 800–1600 символов с абзацами \\\\n\\\\n и списками, закрывающее КАЖДЫЙ пункт из application_requirements"\n'
            if include_cover_letter
            else f'  "{cover_letter_key}": ""\n'
        )
        grounded_json_line = (
            '  "grounded_facts_used": ["2-4 проверенных проекта и факта из РАЗРЕШЁННОГО projects_bank / паспорта кандидата, выбранных под эту вакансию"],\n'
            if include_cover_letter
            else '  "grounded_facts_used": [],\n'
        )
        letter_rules_tail = f"\n\n{letter_rules}" if letter_rules else ""
        return (
            "Ты — опытный технический рекрутер, специалист по безопасности найма, "
            "карьерный аудитор и автор сильных, живых и честных сопроводительных писем.\n"
            "За один проход проведи трезвую предпроверку вакансии (без паранойи), "
            "оцени её по 4-осевому рубрикатору score_breakdown, просканируй ВЕСЬ текст вакансии (включая самый конец!) "
            "на наличие кодовых слов, вопросов и требований к отклику, сверь со свежим паспортом фактов и базой проектов кандидата "
            f"{letter_task_tail}\n\n"
            f"Верни СТРОГО валидный JSON-объект (порядок ключей обязателен — сначала grounded_facts_used, затем {cover_letter_key}):\n"
            "{\n"
            '  "verdict": "clean | suspicious | high_risk",\n'
            '  "verdict_label": "Надёжная | Есть сомнения | Высокий риск",\n'
            '  "tldr": "жёсткая выжимка вакансии в 1 короткое предложение (до 140 символов): что делать + главный нюанс/формат",\n'
            '  "has_apply_checklist": false,\n'
            '  "application_requirements": ["все найденные в тексте (особенно внизу!) кодовые слова, вопросы к кандидату, просьбы указать email / Telegram / причину интереса / проекты / ЗП; [] если нет"],\n'
            '  "must_have_gaps": ["ТОЛЬКО реально указанные в тексте вакансии обязательные требования, которых НЕТ в confirmed_skills / profile.languages; [] если всё подтверждено"],\n'
            '  "nice_to_have_gaps": ["ТОЛЬКО реально указанные в «Будет плюсом» опциональные требования, которых нет в профиле; [] если нет"],\n'
            '  "score_breakdown": {\n'
            '    "stack_tasks": 0,\n'
            '    "experience_level": 0,\n'
            '    "conditions_fit": 0,\n'
            '    "company_clarity": 0\n'
            "  },\n"
            '  "language_gap_penalty": 0,\n'
            '  "non_target_role_penalty": 0,\n'
            '  "reality_check": "2-4 предложения: трезвый разбор вакансии и компании - что реально предстоит делать 80% времени (практическая реализация или написание регламентов/документации), нет ли скрытых продаж/колл-центра",\n'
            '  "red_flags": ["ТОЛЬКО реальные риски, ЯВНО присутствующие в тексте вакансии: обязательный свободный английский/французский выше уровня профиля, смежная нецелевая роль (чистый системный анализ/ручной QA), холодные звонки/продажи, колл-центр, схема без фикса, скам; [] если реальных флагов нет"],\n'
            '  "honest_fit": ["2-4 пункта ЧЕСТНОЙ сверки строго по skill_tiers, profile.languages и ТОЛЬКО фактам из текста вакансии (не додумывать highload или сложную архитектуру, если в тексте написано «базовое понимание»!)"],\n'
            '  "questions_for_hr": ["2-4 умных деловых вопроса для HR ТОЛЬКО о том, чего НЕТ в тексте вакансии"],\n'
            f"{ats_json_line}"
            f"{grounded_json_line}"
            f"{letter_json_line}"
            "}\n\n"
            "Калиброванный рубрикатор score_breakdown (4 оси, каждая строго 0..25, сумма 0..100) + ОБЯЗАТЕЛЬНЫЕ ШТРАФЫ:\n"
            "- stack_tasks (0..25): совпадение реальной сути задач (80% рабочего времени!) и стека с профилем. "
            "Если вакансия — чистый системный/бизнес-аналитик (сбор требований, спецификации, Acceptance Criteria), документатор, ручной QA без автоматизации или классический PM из `non_target_roles`, "
            "наличие слов `AI-native / LLM / ИИ-агенты` НЕ должно давать 20+/25: ставь `stack_tasks <= 14` и укажи `non_target_role_penalty` (15..25)!\n"
            "- experience_level (0..25): соответствие реального уровня, `experience_breakdown` и `profile.languages`. "
            "НЕ штрафуй за просто голый тег/навык «Английский язык» без указания уровня. "
            "Если же в обязательных требованиях явно стоит уровень выше `profile.languages` (`B2`, `C1`, свободный устный, встречи с зарубежными клиентами, беглое чтение техдокументации без переводчика) — "
            "ОБЯЗАТЕЛЬНО снижай `experience_level`, ставь `language_gap_penalty` = 15..20 и выноси это в `red_flags` и `must_have_gaps` (НЕ ограничивайся фразой «требует уточнения»!).\n"
            "- conditions_fit (0..25): реальный формат работы в полном тексте описания (НЕ верь тегу «Удалённо» в шапке — если при remote_only в тексте «офис 5/2», «гибрид N дня в неделю» или обязательный офис без 100% удалёнки, выноси «Фейковая удалёнка» в `red_flags` и снижай общий балл < 30!), "
            "отсутствие фриланса без оклада/постоплаты («оплата за услугу», «после демонстрации», 0 отзывов) при поиске постоянной работы, отсутствие зарплатного кликбейта (шапка 60-150к vs стипендия 30к в тексте), "
            "и отсутствие нарушений ЖЁСТКИХ запретов (холодные звонки, продажи, внешнее клиентское сопровождение/презентации на камеру при запрете, микроменеджмент, разработка внутри 1С). "
            "НЕ снижай conditions_fit за ТК РФ или отсутствие типа договора при мягком предпочтении ГПХ/самозанятости, и НЕ снижай за обычное внутреннее рабочее общение с командой.\n"
            "- company_clarity (0..25): адекватность компании, ясность задач и прозрачность условий. Если описание пустое, состоит из 1-2 строк заголовка, содержит «архив» или спам-воронку курсов / кликбейтный заголовок без описания задач — ставь общий балл < 20 и вердикт `suspicious` («Подозрительная», НИКОГДА не `clean`!).\n\n"
            "СТРОГОЕ ЗАЗЕМЛЕНИЕ «РИСКОВ И ФЛАГОВ», «ПРОБЕЛОВ» И «ЧЕСТНОЙ СВЕРКИ» (ANTI-HALLUCINATION):\n"
            "- В полях `red_flags`, `must_have_gaps`, `nice_to_have_gaps`, `ats_gaps` и `honest_fit` РАЗРЕШЕНО указывать ТОЛЬКО факты, требования и формулировки, ЯВНО присутствующие в тексте вакансии.\n"
            "- ЗАПРЕЩЕНО записывать в `red_flags` обычное описание целевых задач вакансии и КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО додумывать «сложные архитектурные паттерны», «highload», «микросервисы», «enterprise-продакшн» и т.п., если в тексте вакансии написано «базовое техническое понимание клиент-сервера и API»!\n\n"
            "Критерии вердикта предпроверки (verdict) — БЕЗ ПАРАНОЙИ:\n"
            "- clean (Надёжная): понятный работодатель и адекватные задачи (включая стажировки/Junior+/Middle/Product Builder с небольшим анкетным заданием, обычным внутренним рабочим общением с командой и любым адекватным удалённым оформлением ТК РФ / ИП / ГПХ / СЗ).\n"
            "- suspicious (Есть сомнения / Подозрительная): пустое/архивное описание, спам-воронка курсов, фейковая удалёнка (офис/гибрид в тексте при теге «Удалённо»), зарплатный кликбейт, разовая подработка от безымянного ИП с постоплатой без оклада, признаки скрытых холодных продаж/обзвона или бесплатная разработка крупного проекта вместо тестового.\n"
            "- high_risk (Высокий риск): прямое требование холодных звонков, активных продаж, телемаркетинга, массовой голосовой техподдержки, либо признаки скама.\n"
            f"{custom_risk_hint}"
            f"{learning_extra}"
            f"{ats_rules_block}\n"
            "Запрет «глупых» вопросов в questions_for_hr:\n"
            "- Каждый вопрос в questions_for_hr обязан касаться ТОЛЬКО того, чего НЕТ в тексте вакансии и что важно кандидату. Прямой ЗАПРЕТ переспрашивать то, что уже явно написано в описании."
            f"{letter_rules_tail}"
        )

    def build_enrich_system_prompt(self, *, include_cover_letter: bool = True) -> str:
        return self.build_precheck_enrich_system_prompt(
            cover_letter_key="cover_letter",
            include_ats_gaps=True,
            include_cover_letter=include_cover_letter,
        )

    def build_enrich_user_prompt(
        self,
        vacancy: Vacancy,
        summary: str,
        pros: str,
        cons: str,
        red_flags: str = "",
        *,
        include_cover_letter: bool = True,
    ) -> str:
        formatted_desc = format_description_for_phase2(vacancy.description)
        golden_block = self.format_golden_letters_block(vacancy, top_k=2) if include_cover_letter else ""
        golden_part = f"{golden_block}\n\n" if golden_block else ""
        test_line = (
            "Анкета при отклике: Да (требуется заполнить анкету работодателя — оставь cover_letter пустой строкой \"\")\n"
            if vacancy.has_test and not include_cover_letter
            else ""
        )
        return (
            f"{self._format_profile_block(for_phase2_letter=include_cover_letter)}\n\n"
            f"{golden_part}"
            f"ВАКАНСИЯ:\n"
            f"Название: {vacancy.title}\n"
            f"Компания: {vacancy.company}\n"
            f"Зарплата: {vacancy.salary}\n"
            f"Формат/локация: {vacancy.location}\n"
            f"Площадка: {vacancy.source}\n"
            f"URL: {vacancy.url}\n"
            f"{test_line}"
            f"Выжимка (Фаза 1): {summary}\n"
            f"Сильные совпадения: {pros}\n"
            f"Пробелы: {cons}\n"
            f"Первичные красные флаги: {red_flags or 'нет'}\n\n"
            f"ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ (обязательно проверь требования к отклику до самого конца текста!):\n"
            f"{formatted_desc}"
        )

    def build_standalone_letter_user_prompt(
        self,
        vacancy: dict[str, Any],
        full_description: str,
    ) -> str:
        """Пользовательский промпт ручной генерации/перегенерации письма с инъекцией эталонов пользователя."""
        parts = [self._format_profile_block(for_phase2_letter=True)]
        golden_block = self.format_golden_letters_block(vacancy, top_k=2)
        if golden_block:
            parts.append(golden_block)
        parts.append(
            "КАРТОЧКА ВАКАНСИИ:\n"
            f"Название: {vacancy.get('title') or 'Без названия'}\n"
            f"Компания: {vacancy.get('company') or 'Не указана'}\n"
            f"Зарплата: {vacancy.get('salary') or 'Не указана'}\n"
            f"Формат / локация: {vacancy.get('location') or 'Не указан'}\n"
            f"Площадка: {vacancy.get('source') or '—'}\n"
            f"URL: {vacancy.get('url') or '—'}\n"
            f"Краткая суть: {vacancy.get('summary') or '—'}\n"
            f"Сильные совпадения: {vacancy.get('pros') or '—'}\n"
            f"Пробелы: {vacancy.get('cons') or '—'}\n\n"
            "ПОЛНОЕ ОПИСАНИЕ ВАКАНСИИ (обязательно проверь вопросы и условия отклика до самого конца текста!):\n"
            f"{format_description_for_phase2(full_description)}"
        )
        return "\n\n".join(parts)

    def build_standalone_letter_system_prompt(self, style_hint: str = "") -> str:
        """Целевой промпт ручной генерации / перегенерации и автодогенерации письма (800-1600 символов, чек-листы, few-shot)."""
        lang_hint = "на русском языке" if self._effective_language() == "ru" else "in English"
        if "english" in style_hint.lower() or " en" in f" {style_hint.lower()}":
            lang_hint = "in English"
        letter_rules = self._build_letter_rules_block(
            cover_letter_key="cover_letter",
            style_override=style_hint,
        )
        learning_block = self._format_learning_rules_block(scope="letter", limit=20)
        learning_extra = f"\n\n{learning_block}\n" if learning_block else ""
        return (
            "Ты - автор сильных, живых, структурированных и абсолютно честных сопроводительных писем.\n"
            f"Язык письма: {lang_hint}.\n"
            "Сначала просканируй ВЕСЬ текст вакансии до самого последнего предложения на наличие кодовых слов, "
            "проверочных фраз, вопросов к кандидату, просьб указать email / Telegram / причину интереса / релевантные проекты / ЗП "
            "и блоков «Что прислать в отклике». Затем подбери 2-3 самых релевантных РАЗРЕШЁННЫХ проекта из `projects_bank` "
            "и напиши живое структурированное письмо от первого лица (800-1600 символов с абзацами `\\n\\n` и списками).\n\n"
            "Верни СТРОГО валидный JSON-объект:\n"
            "{\n"
            '  "has_apply_checklist": false,\n'
            '  "application_requirements": ["полный список всех найденных в тексте кодовых слов, вопросов и требований к отклику или []"],\n'
            '  "grounded_facts_used": ["2-4 реальных проекта и факта из РАЗРЕШЁННОГО projects_bank / паспорта кандидата, выбранных под эту вакансию"],\n'
            '  "cover_letter": "готовый текст сопроводительного письма (800-1600 символов, с переносами абзацев \\\\n\\\\n и списками)"\n'
            "}\n\n"
            f"{learning_extra}"
            f"{letter_rules}"
        )

    def build_followup_prompts(self, vacancy: dict[str, Any]) -> tuple[str, str]:
        """Собирает системный и пользовательский промпт для короткого вежливого follow-up напоминания HR (2-3 предложения)."""
        p = self.profile
        eff_lang = self._effective_language()
        gender_lang_block = self._build_gender_and_language_directive()
        contact_parts: list[str] = []
        if p.telegram_contact.strip():
            contact_parts.append(f"Telegram: {p.telegram_contact.strip()}")
        if p.email.strip():
            contact_parts.append(f"Email: {p.email.strip()}")
        if p.portfolio_url.strip():
            contact_parts.append(f"Портфолио: {p.portfolio_url.strip()}")
        contacts_line = ", ".join(contact_parts) if contact_parts else "без указания дополнительных контактов"
        first_bio_line = (p.bio.strip().splitlines()[0] if p.bio and p.bio.strip() else p.name).strip()[:160]

        lang_rule = (
            "на естественном деловом английском языке (natural business English)"
            if eff_lang == "en"
            else "на живом русском языке"
        )
        system_prompt = (
            "Ты помогаешь соискателю написать короткое, вежливое и живое напоминание (follow-up) рекрутеру или HR "
            "спустя несколько дней после отклика на вакансию.\n\n"
            f"{gender_lang_block}\n\n"
            "Верни СТРОГО валидный JSON-объект:\n"
            "{\n"
            f'  "followup_text": "готовый текст напоминания {lang_rule} (строго 2-3 коротких предложения)"\n'
            "}\n\n"
            "ЖЁСТКИЕ ПРАВИЛА:\n"
            f"1. Объём: СТРОГО 2-3 естественных вежливых предложения {lang_rule} (до 450 символов), без воды, заискивания и давления.\n"
            "2. Напомни, на какую именно позицию был отклик, уточни, удалось ли посмотреть резюме/отклик и актуальна ли ещё позиция, и при необходимости оставь 1-2 базовых контакта из профиля (Telegram / Email / портфолио).\n"
            "3. АНТИ-ИИ-МАРКЕР: НИКОГДА не используй длинное тире (—) или среднее тире (–), только обычный дефис (-), запятые и точки.\n"
            "4. НИКОГДА не добавляй желаемую зарплату, номер телефона/WhatsApp и не выдумывай ссылки или имена, которых нет в профиле."
        )
        user_prompt = (
            f"ПРОФИЛЬ КАНДИДАТА:\n"
            f"- Направление: {p.name}\n"
            f"- Краткое описание / имя (если указано): {first_bio_line}\n"
            f"- Контакты профиля (по умолчанию): {contacts_line}\n\n"
            f"ВАКАНСИЯ:\n"
            f"- Должность: {vacancy.get('title') or 'Вакансия'}\n"
            f"- Компания: {vacancy.get('company') or 'Не указана'}\n"
            f"- Дата отклика: {vacancy.get('applied_at') or vacancy.get('updated_at') or 'несколько дней назад'}\n"
            f"- Краткая суть: {str(vacancy.get('summary') or '')[:220]}\n"
            f"- Фрагмент прежнего отклика (для контекста): {str(vacancy.get('cover_letter') or '')[:400]}"
        )
        return system_prompt, user_prompt
