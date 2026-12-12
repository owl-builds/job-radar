"""Тесты мульти-LLM роутера (fallback) и 2-фазного батч-скорера."""

from __future__ import annotations

import json

from job_radar.config_schema import LLMProviderConfig, ProfileConfig, ScoringConfig
from job_radar.llm.providers import BaseLLMProvider, LLMCallResult, extract_json_text
from job_radar.llm.router import LLMRouter
from job_radar.llm.scorer import TwoPhaseScorer
from job_radar.sources.base import Vacancy


class _FakeProvider(BaseLLMProvider):
    def __init__(self, responses: list[str | Exception], name: str = "fake") -> None:
        cfg = LLMProviderConfig(provider="openai_compatible", model=name, rpm_limit=0, max_retries=2)
        super().__init__(cfg, api_key="test")
        self._responses = list(responses)
        self.calls = 0

    def complete_json(self, system_prompt: str, user_prompt: str) -> LLMCallResult:
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return LLMCallResult(raw_text=item, model=self.config.model, provider="openai_compatible", input_tokens=100, output_tokens=50)


def _sample_vacancies() -> list[Vacancy]:
    return [
        Vacancy(source="hh", external_id="1", title="Python AI Dev", company="A", url="https://hh.ru/1", description="Python LLM"),
        Vacancy(source="hh", external_id="2", title="Java Enterprise", company="B", url="https://hh.ru/2", description="Java Spring"),
        Vacancy(source="hh", external_id="3", title="n8n Automation", company="C", url="https://hh.ru/3", description="n8n + bots"),
    ]


def test_extract_json_text_strips_markdown_fences() -> None:
    raw = 'Вот ваш JSON:\n```json\n{"items": [{"item_id": "0", "score": 80}]}\n```\nГотово.'
    cleaned = extract_json_text(raw)
    assert json.loads(cleaned)["items"][0]["score"] == 80


def test_router_fallback_on_auth_or_rate_limit() -> None:
    failing = _FakeProvider([RuntimeError("401 Unauthorized")], name="primary")
    backup = _FakeProvider(
        [
            json.dumps(
                {
                    "items": [
                        {"item_id": "0", "score": 88, "summary": "Отлично", "pros": "Python", "cons": "—", "red_flags": ""}
                    ]
                }
            ),
            json.dumps({"cover_letter": "Привет! Интересна роль.", "ats_gaps": "Добавить Docker"}),
        ],
        name="backup",
    )
    router = LLMRouter(providers=[failing, backup], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python dev", scoring=ScoringConfig(min_score=70, batch_size=5))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert len(outcomes) == 1
    assert outcomes[0].status == "scored"
    assert outcomes[0].score == 88
    assert outcomes[0].cover_letter == "Привет! Интересна роль."
    assert outcomes[0].ats_gaps == "Добавить Docker"
    assert outcomes[0].llm_model == "openai_compatible:backup"


def test_two_phase_batch_scoring_enriches_only_matches() -> None:
    batch_json = json.dumps(
        {
            "items": [
                {"item_id": "0", "score": 85, "summary": "AI + Python", "pros": "Стек", "cons": "—", "red_flags": ""},
                {"item_id": "1", "score": 15, "summary": "Java", "pros": "—", "cons": "Другой стек", "red_flags": ""},
                {"item_id": "2", "score": 72, "summary": "n8n боты", "pros": "Автоматизация", "cons": "—", "red_flags": "Нет вилки"},
            ]
        }
    )
    enrich_1 = json.dumps({"cover_letter": "Письмо #1", "ats_gaps": "Подсветить LLM"})
    enrich_2 = json.dumps({"cover_letter": "Письмо #2", "ats_gaps": "Подсветить n8n"})

    prov = _FakeProvider([batch_json, enrich_1, enrich_2], name="batch-model")
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python/AI", scoring=ScoringConfig(min_score=65, batch_size=6))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies(_sample_vacancies())
    # 1 вызов Фазы 1 на все 3 вакансии + 2 вызова Фазы 2 (только для score >= 65) = 3 вызова всего
    assert prov.calls == 3
    assert outcomes[0].score == 85 and outcomes[0].cover_letter == "Письмо #1"
    assert outcomes[1].score == 15 and outcomes[1].cover_letter == ""
    assert outcomes[2].score == 72 and outcomes[2].cover_letter == "Письмо #2"
    assert outcomes[2].red_flags == "Нет вилки"


def test_scorer_marks_ai_error_when_all_providers_fail() -> None:
    prov = _FakeProvider([RuntimeError("500 Internal"), RuntimeError("500 Internal")], name="broken")
    router = LLMRouter(providers=[prov], retry_sleep_scale=0.0)
    profile = ProfileConfig(id="p1", name="Test", bio="Python", scoring=ScoringConfig(batch_size=1))
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert outcomes[0].status == "ai_error"
    assert outcomes[0].score == 0
    assert "500" in outcomes[0].error_msg


def test_router_switches_immediately_on_404_not_found() -> None:
    dead = _FakeProvider([RuntimeError("404 NOT_FOUND: model no longer available")], name="old-model")
    alive = _FakeProvider(
        [
            json.dumps(
                {
                    "items": [
                        {"item_id": "0", "score": 80, "summary": "OK", "pros": "Python", "cons": "—", "red_flags": ""}
                    ]
                }
            )
        ],
        name="gemini-3.5-flash-lite",
    )
    router = LLMRouter(providers=[dead, alive], retry_sleep_scale=0.0)
    profile = ProfileConfig(
        id="p1",
        name="Test",
        bio="Python",
        scoring=ScoringConfig(min_score=90, batch_size=5, generate_cover_letter=False),
    )
    scorer = TwoPhaseScorer(router=router, profile=profile)

    outcomes = scorer.score_vacancies([_sample_vacancies()[0]])
    assert dead.calls == 1  # Мгновенный переход без повторных попыток на 404
    assert outcomes[0].status == "scored"
    assert outcomes[0].llm_model == "openai_compatible:gemini-3.5-flash-lite"
