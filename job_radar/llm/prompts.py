"""Динамическая сборка системных и пользовательских промптов строго из ProfileConfig + Self-Learning фидбек."""

from __future__ import annotations

from typing import Any

from job_radar.config_schema import ProfileConfig
from job_radar.sources.base import Vacancy


class PromptBuilder:
    """Генерирует универсальные промпты под любой профиль, стек, грейд, язык и историю фидбека."""

    def __init__(
        self,
        profile: ProfileConfig,
        feedback_examples: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.profile = profile
        self.feedback_examples = feedback_examples or {"liked": [], "disliked": []}

    def _format_profile_block(self) -> str:
        p = self.profile
        parts: list[str] = [f"ПРОФИЛЬ КАНДИДАТА ({p.name}):"]
        if p.bio:
            parts.append(p.bio.strip())
        if p.must_have:
            parts.append("КРИТИЧЕСКИ ВАЖНО (must-have):\n" + "\n".join(f"- {x}" for x in p.must_have))
        if p.nice_to_have:
            parts.append("ЖЕЛАТЕЛЬНЫЕ ПЛЮСЫ (nice-to-have):\n" + "\n".join(f"- {x}" for x in p.nice_to_have))
        if p.deal_breakers:
            parts.append(
                "ЖЁСТКИЕ СТОП-ФАКТОРЫ (если совпало — ставь оценку <= 35):\n"
                + "\n".join(f"- {x}" for x in p.deal_breakers)
            )
        fb_block = self._format_feedback_block()
        if fb_block:
            parts.append(fb_block)
        return "\n\n".join(parts)

    def _format_feedback_block(self) -> str:
        liked = self.feedback_examples.get("liked") or []
        disliked = self.feedback_examples.get("disliked") or []
        if not liked and not disliked:
            return ""
        lines = ["КАЛИБРОВКА ПО НЕДАВНЕМУ ФИДБЕКУ КАНДИДАТА (учитывай при скоринге):"]
        if liked:
            lines.append("Кандидату ПОНРАВИЛИСЬ / откликнулся (похожим повышай оценку):")
            for item in liked[:5]:
                lines.append(
                    f"  + {item.get('title', '')} | {item.get('company', '')} | {item.get('salary', '')} — {str(item.get('summary', ''))[:100]}"
                )
        if disliked:
            lines.append("Кандидат СКРЫЛ / дизлайкнул (похожим снижай оценку):")
            for item in disliked[:5]:
                note = f" (причина: {item['user_notes']})" if item.get("user_notes") else ""
                lines.append(
                    f"  - {item.get('title', '')} | {item.get('company', '')}{note} — {str(item.get('summary', ''))[:100]}"
                )
        return "\n".join(lines)

    def build_batch_scoring_system_prompt(self) -> str:
        lang_hint = "на русском языке" if self.profile.language == "ru" else "in English"
        red_flags_line = (
            '      "red_flags": "красные флаги из описания (тестовое на неделю, нет вилки, овертаймы, агентство) или пустая строка (до 140 символов)"'
            if self.profile.scoring.extract_red_flags
            else '      "red_flags": ""'
        )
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
            '      "pros": "что совпадает с профилем кандидата (до 180 символов)",\n'
            '      "cons": "чего не хватает или риски по профилю (до 180 символов)",\n'
            f"{red_flags_line}\n"
            "    }\n"
            "  ]\n"
            "}\n\n"
            "Шкала оценки score (0..100):\n"
            "- 80-100: точное попадание по стеку, задачам, уровню и формату работы.\n"
            "- 60-79: хорошее/смежное совпадение, стоит рассмотреть.\n"
            "- 36-59: частичное совпадение, заметные пробелы по требованиям.\n"
            "- 0-35: не подходит или сработал хотя бы один жёсткий стоп-фактор (deal_breakers) из профиля.\n\n"
            "Обязательно верни ровно по одной записи в массиве items для КАЖДОГО входного item_id без пропусков."
        )

    def build_batch_scoring_user_prompt(self, indexed_vacancies: list[tuple[str, Vacancy]]) -> str:
        blocks: list[str] = [self._format_profile_block(), "СПИСОК ВАКАНСИЙ ДЛЯ ОЦЕНКИ:"]
        for item_id, vac in indexed_vacancies:
            blocks.append(
                f"--- ITEM_ID: {item_id} ---\n"
                f"Источник: {vac.source}\n"
                f"Название: {vac.title}\n"
                f"Компания: {vac.company}\n"
                f"Зарплата: {vac.salary}\n"
                f"Формат/локация: {vac.location}\n"
                f"Описание:\n{vac.description[:1800]}"
            )
        return "\n\n".join(blocks)

    def build_enrich_system_prompt(self) -> str:
        p = self.profile
        lang_hint = "на русском языке" if p.language == "ru" else "in English"
        constraints = (
            "\n".join(f"- {c}" for c in p.letter_constraints)
            if p.letter_constraints
            else "- Без канцелярита, штампов и выдуманного опыта."
        )
        return (
            "Ты — карьерный копирайтер и ATS-консультант.\n"
            f"Напиши персональный черновик сопроводительного письма и краткие ATS-подсказки {lang_hint}.\n\n"
            "Верни СТРОГО валидный JSON-объект:\n"
            "{\n"
            '  "cover_letter": "короткое письмо от первого лица (3-4 плотных предложения, ~350-550 знаков, удобно копировать с телефона)",\n'
            '  "ats_gaps": "2-3 коротких пункта: какие навыки/формулировки подсветить в резюме под эту вакансию (до 240 символов)"\n'
            "}\n\n"
            "ХУК В 1-М ПРЕДЛОЖЕНИИ: начинай НЕ со скучного «Здравствуйте, меня заинтересовала вакансия», "
            "а сразу с живого захода в конкретную задачу, продукт или боль компании из описания вакансии.\n"
            f"Стиль письма: {p.letter_style}\n"
            f"Ограничения для письма:\n{constraints}\n"
            "Опирайся строго на факты из профиля кандидата, не выдумывай опыт."
        )

    def build_enrich_user_prompt(self, vacancy: Vacancy, summary: str, pros: str, cons: str) -> str:
        return (
            f"{self._format_profile_block()}\n\n"
            f"ВАКАНСИЯ:\n"
            f"Название: {vacancy.title}\n"
            f"Компания: {vacancy.company}\n"
            f"Зарплата: {vacancy.salary}\n"
            f"Формат/локация: {vacancy.location}\n"
            f"Выжимка: {summary}\n"
            f"Сильные совпадения: {pros}\n"
            f"Пробелы: {cons}\n"
            f"Описание:\n{vacancy.description[:2400]}"
        )
