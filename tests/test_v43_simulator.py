"""Тесты для симулятора собеседований и помощника HR-ответов (Поток 3, v4.3.0)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from job_radar.v4_intel.interview_simulator import (
    evaluate_interview_answer,
    generate_interview_question,
    suggest_hr_replies,
)
from job_radar.v43_simulator_api import (
    SIMULATOR_ROUTES,
    handle_hr_reply_suggest,
    handle_sim_evaluate,
    handle_sim_question,
    handle_v43_simulator_post,
)

_FORBIDDEN_DASHES_RE = re.compile(r"[\u2013\u2014]")
_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _assert_clean_text_tree(obj: Any) -> None:
    if isinstance(obj, str):
        assert not _FORBIDDEN_DASHES_RE.search(obj), f"Найдено длинное/среднее тире: {obj!r}"
        assert not _EMOJI_RE.search(obj), f"Найден эмодзи: {obj!r}"
    elif isinstance(obj, list):
        for item in obj:
            _assert_clean_text_tree(item)
    elif isinstance(obj, dict):
        for val in obj.values():
            _assert_clean_text_tree(val)


def _sample_vacancy() -> dict[str, Any]:
    return {
        "id": 42,
        "profile_id": "main",
        "title": "Python Backend Developer",
        "company": "СеверКод",
        "salary": "220 000 - 280 000 руб.",
        "description": (
            "Ищем разработчика на Python, FastAPI, PostgreSQL и Docker. "
            "Нужно развивать API, разбирать ошибки и работать с Kubernetes."
        ),
        "cons": "Нет коммерческого опыта с Kubernetes",
        "ats_gaps": "Kubernetes",
    }


def _sample_profile(gender_mode: str = "auto", target_language: str = "ru") -> dict[str, Any]:
    return {
        "id": "main",
        "name": "Основной профиль",
        "role": "Python разработчик",
        "gender_mode": gender_mode,
        "target_language": target_language,
        "salary_expectation": "240 000 руб. на руки",
        "skill_tiers": {
            "hands_on_experience": ["Python", "FastAPI", "PostgreSQL"],
            "ai_assisted_stack": ["Docker"],
            "hard_no_claims": ["Kubernetes", "Go"],
        },
        "real_cases": [
            "Ускорил обработку заявок через FastAPI и PostgreSQL на 35% за 2 недели.",
        ],
        "excluded_projects_for_letters": ["СекретныйПроектХ"],
    }


class _FakeDB:
    def __init__(self, rows: dict[int, dict[str, Any]]) -> None:
        self._rows = rows

    def get_vacancy_by_id(self, vacancy_id: int) -> dict[str, Any] | None:
        return self._rows.get(vacancy_id)


class _BrokenRouter:
    is_available = True

    def complete_structured(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("mock llm outage")


class _DishonestEvalRouter:
    is_available = True

    def complete_structured(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "score_10": 9,
            "strengths": ["Чёткая структура \u2014 без воды"],
            "gaps": ["Стоит упомянуть СекретныйПроектХ"],
            "improved_answer": "Я 5 лет строил кластеры Kubernetes в проде и веду СекретныйПроектХ.",
            "next_tip": "Расскажите увереннее \u2013 и добавьте детали.",
        }


class _MaleHrReplyRouter:
    is_available = True

    def complete_structured(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "detected_topic": "salary_negotiation",
            "red_flags": ["Скрытая вилка \u2014 уточните бюджет"],
            "replies": [
                {
                    "tone": "short",
                    "label": "Коротко и по делу",
                    "text": "Добрый день! Я ознакомился с вакансией и готов обсудить вилку.",
                },
                {
                    "tone": "confident",
                    "label": "Уверенно и структурно",
                    "text": "Здравствуйте! Я заинтересован в роли, буду рад обсудить детали и условия.",
                },
                {
                    "tone": "clarify",
                    "label": "С уточняющим вопросом",
                    "text": "Добрый день! Я посмотрел описание \u2014 подскажите бюджет на позицию?",
                },
            ],
        }


@pytest.mark.parametrize("mode", ["hr", "tech", "tricky"])
def test_generate_question_all_modes_no_repeats(mode: str) -> None:
    vac = _sample_vacancy()
    prof = _sample_profile()
    history_str: list[str] = []
    seen_ids: set[str] = set()

    for _ in range(5):
        res = generate_interview_question(vac, prof, mode=mode, history=history_str)
        assert res["ok"] is True
        assert res["mode"] == mode
        assert res["question_id"].startswith(f"q_{mode}_")
        assert res["question_id"] not in seen_ids
        assert res["question"] not in history_str
        assert res["what_they_check"]
        assert res["hint"]
        _assert_clean_text_tree(res)

        seen_ids.add(res["question_id"])
        history_str.append(res["question"])

    # Проверяем также history в формате list[dict]
    history_dicts = [{"question_id": qid, "question": q} for qid, q in zip(seen_ids, history_str, strict=False)]
    next_q = generate_interview_question(vac, prof, mode=mode, history=history_dicts)
    assert next_q["question"] not in history_str
    assert next_q["question_id"] not in seen_ids
    _assert_clean_text_tree(next_q)


def test_generate_question_english_target_language() -> None:
    res = generate_interview_question(
        _sample_vacancy(),
        _sample_profile(target_language="en"),
        mode="tech",
    )
    assert res["ok"] is True
    assert re.search(r"[A-Za-z]{4,}", res["question"])
    assert not re.search(r"[А-Яа-яЁё]", res["question"])
    _assert_clean_text_tree(res)


def test_evaluate_answer_fallback_and_scoring_order() -> None:
    vac = _sample_vacancy()
    prof = _sample_profile()
    question = "Расскажите о практической задаче с FastAPI и PostgreSQL."

    short_eval = evaluate_interview_answer(vac, prof, question, "Нормально работал.")
    strong_eval = evaluate_interview_answer(
        vac,
        prof,
        question,
        (
            "Я настроил асинхронный сервис на FastAPI и оптимизировал запросы в PostgreSQL, "
            "после чего время ответа снизилось на 35% за 2 недели. В результате команда быстрее "
            "обрабатывает заявки без лишней нагрузки на базу."
        ),
    )

    for res in (short_eval, strong_eval):
        assert res["ok"] is True
        assert isinstance(res["score_10"], int)
        assert 1 <= res["score_10"] <= 10
        assert isinstance(res["strengths"], list) and len(res["strengths"]) >= 1
        assert isinstance(res["gaps"], list) and len(res["gaps"]) >= 1
        assert res["improved_answer"]
        assert res["next_tip"]
        _assert_clean_text_tree(res)

    assert strong_eval["score_10"] > short_eval["score_10"]


def test_evaluate_answer_broken_llm_and_honesty_guard() -> None:
    vac = _sample_vacancy()
    prof = _sample_profile(gender_mode="female")
    question = "Есть ли у вас опыт с Kubernetes?"

    fb_res = evaluate_interview_answer(
        vac,
        prof,
        question,
        "Коммерческого опыта нет, но готова быстро освоить базу на смежных задачах с Docker.",
        llm_router=_BrokenRouter(),
    )
    assert fb_res["ok"] is True
    assert 1 <= fb_res["score_10"] <= 10
    _assert_clean_text_tree(fb_res)

    guarded = evaluate_interview_answer(
        vac,
        prof,
        question,
        "Опыта с Kubernetes нет, но работаю с FastAPI и PostgreSQL.",
        llm_router=_DishonestEvalRouter(),
    )
    assert "секретныйпроектх" not in guarded["improved_answer"].lower()
    assert "5 лет строил кластеры" not in guarded["improved_answer"].lower()
    assert all("секретныйпроектх" not in g.lower() for g in guarded["gaps"])
    _assert_clean_text_tree(guarded)


def test_suggest_hr_replies_female_mode_and_red_flags() -> None:
    prof = _sample_profile(gender_mode="female")
    res = suggest_hr_replies(
        {
            "hr_message": (
                "Добрый день! Вилку не раскрываем до финального созвона. "
                "Перед встречей нужно сделать бесплатное тестовое задание на 3 дня."
            ),
            "profile": prof,
            "vacancy": _sample_vacancy(),
            "user_goal": "уточнить вилку и лимит по времени",
            "gender_mode": "female",
            "target_language": "ru",
        }
    )

    assert res["ok"] is True
    assert len(res["replies"]) == 3
    assert [r["tone"] for r in res["replies"]] == ["short", "confident", "clarify"]
    assert len(res["red_flags"]) >= 2

    combined = " ".join(r["text"] for r in res["replies"]).lower()
    assert not re.search(r"(?<![а-яё])(?:готов|буду рад|ознакомился|заинтересован)(?![а-яё])", combined)
    assert any(w in combined for w in ("готова", "ознакомилась", "заинтересована", "рада"))
    _assert_clean_text_tree(res)


def test_suggest_hr_replies_normalizes_male_llm_to_female() -> None:
    res = suggest_hr_replies(
        hr_message="Подскажите ваши ожидания по зарплате и когда сможете выйти?",
        profile=_sample_profile(gender_mode="female"),
        vacancy=_sample_vacancy(),
        gender_mode="female",
        llm_router=_MaleHrReplyRouter(),
    )
    assert res["ok"] is True
    assert len(res["replies"]) == 3
    combined = " ".join(r["text"] for r in res["replies"]).lower()
    assert "ознакомилась" in combined
    assert "готова" in combined
    assert "заинтересована" in combined
    assert "буду рада" in combined
    assert "посмотрела" in combined
    assert not re.search(r"(?<![а-яё])(?:ознакомился|заинтересован|готов|посмотрел)(?![а-яё])", combined)
    _assert_clean_text_tree(res)


def test_api_handlers_and_validation() -> None:
    vac = _sample_vacancy()
    prof = _sample_profile(gender_mode="female")
    db = _FakeDB({42: vac})
    cfg = {"active_profile_id": "main", "profiles": [prof]}

    # Question OK
    q_body, q_status = handle_sim_question(
        db,
        cfg,
        {"vacancy_id": 42, "mode": "tech", "history": []},
    )
    assert q_status == 200
    assert q_body["ok"] is True
    assert q_body["mode"] == "tech"
    _assert_clean_text_tree(q_body)

    # Question validation errors
    _, bad_mode_status = handle_sim_question(db, cfg, {"vacancy_id": 42, "mode": "invalid"})
    assert bad_mode_status == 400
    _, bad_vid_status = handle_sim_question(db, cfg, {"vacancy_id": "abc"})
    assert bad_vid_status == 400
    _, nf_status = handle_sim_question(db, cfg, {"vacancy_id": 999})
    assert nf_status == 404

    # Evaluate OK & 400
    ev_body, ev_status = handle_sim_evaluate(
        db,
        cfg,
        {
            "vacancy_id": 42,
            "question": q_body["question"],
            "user_answer": "Настроила FastAPI и ускорила запросы в PostgreSQL на 30%.",
        },
    )
    assert ev_status == 200
    assert ev_body["ok"] is True
    assert 1 <= ev_body["score_10"] <= 10
    _assert_clean_text_tree(ev_body)

    _, ev_empty_status = handle_sim_evaluate(
        db,
        cfg,
        {"vacancy_id": 42, "question": "Вопрос?", "user_answer": "   "},
    )
    assert ev_empty_status == 400

    # HR reply OK & 400 on empty input
    hr_body, hr_status = handle_hr_reply_suggest(
        db,
        cfg,
        {
            "vacancy_id": 42,
            "hr_message": "Добрый день! Удобно ли завтра созвониться на 20 минут?",
            "gender_mode": "female",
        },
    )
    assert hr_status == 200
    assert hr_body["ok"] is True
    assert len(hr_body["replies"]) == 3
    _assert_clean_text_tree(hr_body)

    for empty_msg in ("", "   \n\t "):
        err_body, err_status = handle_hr_reply_suggest(db, cfg, {"hr_message": empty_msg})
        assert err_status == 400
        assert err_body["ok"] is False
        _assert_clean_text_tree(err_body)

    # Router dispatch
    assert set(SIMULATOR_ROUTES) == {
        "/api/v4/interview-sim/question",
        "/api/v4/interview-sim/evaluate",
        "/api/v4/interview-sim/transcribe",
        "/api/v4/hr-reply/suggest",
    }
    routed = handle_v43_simulator_post(
        "/api/v4/hr-reply/suggest",
        {"hr_message": "Готовы сделать оффер!"},
        db=db,
        config=cfg,
    )
    assert routed is not None and routed[1] == 200
    assert handle_v43_simulator_post("/api/v4/other", {}, db=db, config=cfg) is None
