"""Юнит-тесты интеллектуального ядра Отклик v4.0 (`job_radar/v4_intel/`)."""

from __future__ import annotations

import json
import random
import socket
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from job_radar.config_schema import CandidateFactSheet, ProfileConfig, ScoringConfig, SkillTiers
from job_radar.v4_intel import (
    call_local_ollama,
    compute_duplicate_clusters,
    compute_market_insights,
    generate_interview_prep,
    generate_resume_recommendations,
    probe_local_ollama,
)
from job_radar.v4_intel.local_ollama_bridge import strip_think_blocks
from job_radar.v4_intel.resume_tailor import is_skill_in_profile


def _assert_no_unicode_dashes(obj: Any) -> None:
    """Рекурсивно проверяет отсутствие длинных и средних тире (U+2014, U+2013 и аналогов)."""
    forbidden = ("\u2014", "\u2013", "\u2012", "\u2015", "&mdash;", "&ndash;")
    if isinstance(obj, str):
        for ch in forbidden:
            assert ch not in obj, f"Обнаружено запрещенное тире {ch!r} в строке: {obj!r}"
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_unicode_dashes(item)
    elif isinstance(obj, dict):
        for val in obj.values():
            _assert_no_unicode_dashes(val)


def _start_local_http_server(
    handler_fn: Callable[[str, str, dict[str, Any]], tuple[int, bytes]],
) -> tuple[ThreadingHTTPServer, str]:
    """Поднимает настоящий локальный HTTP-сервер на ephemeral-порту 127.0.0.1:0 для тестов Ollama."""

    class _Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body_bytes = self.rfile.read(length) if length > 0 else b""
            body_json: dict[str, Any] = {}
            if body_bytes:
                try:
                    parsed = json.loads(body_bytes.decode("utf-8"))
                    if isinstance(parsed, dict):
                        body_json = parsed
                except Exception:
                    body_json = {}
            status, payload = handler_fn(method, self.path, body_json)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def log_message(self, fmt: str, *args: Any) -> None:
            _ = (fmt, args)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def _sample_profile_dict() -> dict[str, Any]:
    return {
        "name": "Инженер автоматизации / Аналитик данных",
        "bio": (
            "Автоматизирую регулярную отчетность на Python и SQL, настраиваю парсинг открытых данных "
            "и дашборды. Нет коммерческого опыта с Kubernetes и промышленными кластерами."
        ),
        "languages": {
            "ru": "родной",
            "en": "B1 — чтение документации и рабочая переписка",
        },
        "excluded_projects_for_letters": ["SecretNDAProject", "InternalBillingTool"],
        "honesty_rules": "Не завышать коммерческий стаж и не выдавать пет-проекты за боевой продакшен.",
        "skill_tiers": {
            "hands_on_experience": [
                "SQL (запросы, агрегации), Python (скрипты автоматизации, парсинг), Excel, Linux, Git"
            ],
            "ai_assisted_stack": [
                "FastAPI, Docker (сборка сервисов и контейнеров через ИИ-ассистентов с ручной проверкой)"
            ],
            "hard_no_claims": [
                "Kubernetes",
                "Kafka",
                "Scala",
                "Администрирование промышленных кластеров",
            ],
        },
        "projects_bank": (
            "1. Автоматизация еженедельной сводки на Python и SQL с проверкой расхождений.\n"
            "2. SecretNDAProject — закрытый внутренний контур."
        ),
        "real_cases": "Перевел ручную сверку 4 таблиц Excel в автоматический скрипт на Python с отчетом об ошибках.",
        "search": {
            "queries": ["Python автоматизация", "Аналитик данных"],
            "stop_words_title": ["senior", "продажи", "1с"],
        },
        "scoring": {"min_score": 60},
        "deal_breakers": ["Холодные звонки", "1С"],
    }


# ============================================================================
# Блок 1: dedup_cluster.py
# ============================================================================


def test_dedup_cross_platform_legal_forms_and_recommended_priority() -> None:
    desc_full = (
        "Разрабатываем платформу автоматизации отчетности и интеграций на Python, FastAPI, PostgreSQL и Redis. "
        "Нужно проектировать конвейеры сбора данных, проверять качество выгрузок, писать автотесты и "
        "сопровождать фоновые воркеры обработки документов в распределенной системе. " * 3
    )
    desc_short_tg = (
        "Ищем разработчика для платформы автоматизации отчетности и интеграций на Python, FastAPI, PostgreSQL и Redis. "
        "Задачи: конвейеры сбора данных, проверка выгрузок, автотесты, фоновые воркеры обработки документов."
    )
    vacancies = [
        {
            "id": 101,
            "title": "Python Backend Developer (удаленно)",
            "company": "ООО «Вектор Софт» (Москва)",
            "source": "hh",
            "url": "https://hh.ru/vacancy/55511122",
            "salary": "160 000 - 210 000 ₽",
            "score": 68,
            "description": desc_full,
            "audit_verdict": "clean",
        },
        {
            "id": 102,
            "title": "Python Backend разработчик",
            "company": "Вектор Софт",
            "source": "zarplata",
            "url": "https://zarplata.ru/jobs/vector-backend-2",
            "salary": "160 000 - 210 000 ₽",
            "score": 66,
            "description": desc_full[:350],
        },
        {
            "id": 103,
            "title": "Python Backend Developer",
            "company": "Telegram @py_channel",
            "source": "tg:py_channel",
            "url": "https://t.me/py_channel/991",
            "salary": "См. пост",
            "score": 88,  # Выше балл, но короткий TG-репост не должен победить верифицированный hh!
            "description": desc_short_tg,
        },
        {
            "id": 999,
            "title": "Уникальный дизайнер интерфейсов",
            "company": "ТОО Студия Палитра",
            "source": "habr",
            "url": "https://career.habr.com/vacancies/999000",
            "salary": "150 000 ₽",
            "score": 70,
            "description": "Создание дизайн-системы, прототипов в Figma и проведение UX-исследований.",
        },
    ]

    clusters = compute_duplicate_clusters(vacancies)
    assert set(clusters.keys()) == {101, 102, 103}
    assert 999 not in clusters

    expected_cluster_id = clusters[101]["cluster_id"]
    assert expected_cluster_id.startswith("cl_")
    for vid in (101, 102, 103):
        entry = clusters[vid]
        assert set(entry.keys()) == {"cluster_id", "duplicate_count", "recommended_id", "siblings"}
        assert entry["cluster_id"] == expected_cluster_id
        assert entry["duplicate_count"] == 3
        assert entry["recommended_id"] == 101
        sib_ids = [s["id"] for s in entry["siblings"]]
        assert vid not in sib_ids
        assert len(sib_ids) == 2
        for s in entry["siblings"]:
            assert set(s.keys()) == {"id", "source", "url", "salary", "score"}
            assert isinstance(s["id"], int)
            assert isinstance(s["score"], int)


def test_dedup_brand_aliases_kazakh_diacritics_and_sm_company() -> None:
    desc_y = (
        "Разработка сервисов поиска и ранжирования каталога на Python, PostgreSQL, ClickHouse и Docker. "
        "Оптимизация запросов, мониторинг задержек, покрытие интеграционными тестами и релизные циклы."
    )
    desc_kz = (
        "Сопровождение биллинговых интеграций и аналитических витрин на SQL, Python, Airflow и Linux. "
        "Автоматизация сверок трафика, контроль SLA и документирование регламентов."
    )
    vacancies = [
        {
            "id": 1,
            "title": "Middle Python разработчик",
            "company": "ООО «Яндекс Технологии»",
            "source": "hh",
            "url": "https://example.test/y1",
            "salary": "220 000 ₽",
            "score": 75,
            "description": desc_y,
        },
        {
            "id": 2,
            "title": "Middle Python Developer",
            "company": "Yandex",
            "source": "habr",
            "url": "https://example.test/y2",
            "salary": "220 000 ₽",
            "score": 72,
            "description": desc_y,
        },
        {
            "id": 3,
            "title": "Инженер данных Python",
            "company": "ТОО «Қазақтелеком»",
            "source": "hh_kz",
            "url": "https://example.test/kz1",
            "salary": "700 000 KZT",
            "score": 68,
            "description": desc_kz,
        },
        {
            "id": 4,
            "title": "Инженер данных Python",
            "company": "Казахтелеком",
            "source": "getmatch",
            "url": "https://example.test/kz2",
            "salary": "700 000 KZT",
            "score": 66,
            "description": desc_kz,
        },
        {
            "id": 5,
            "title": "Системный аналитик",
            "company": "СМ-Клиника",
            "source": "hh",
            "url": "https://example.test/sm1",
            "salary": "140 000 ₽",
            "score": 60,
            "description": "Сбор требований медицинских модулей и интеграция лабораторных систем.",
        },
        {
            "id": 6,
            "title": "Системный аналитик",
            "company": "ООО «СМ-Клиника»",
            "source": "rabota",
            "url": "https://example.test/sm2",
            "salary": "140 000 ₽",
            "score": 58,
            "description": "Сбор требований медицинских модулей и интеграция лабораторных систем.",
        },
    ]

    clusters = compute_duplicate_clusters(vacancies)
    assert clusters[1]["cluster_id"] == clusters[2]["cluster_id"]
    assert clusters[3]["cluster_id"] == clusters[4]["cluster_id"]
    assert clusters[5]["cluster_id"] == clusters[6]["cluster_id"]
    assert len({clusters[1]["cluster_id"], clusters[3]["cluster_id"], clusters[5]["cluster_id"]}) == 3


def test_dedup_grade_spec_stack_guards_including_brackets_and_plus() -> None:
    same_desc = (
        "Разработка и поддержка высоконагруженных API, очередей сообщений, баз данных, "
        "мониторинга, логирования, покрытия тестами и взаимодействия с продуктовой командой."
    )
    vacancies = [
        # Разные грейды в скобках
        {"id": 10, "title": "Python-разработчик (Junior)", "company": "ООО Квант", "source": "hh", "url": "https://ex.test/10", "salary": "100 000 ₽", "score": 65, "description": same_desc},
        {"id": 11, "title": "Python-разработчик (Senior)", "company": "ООО Квант", "source": "habr", "url": "https://ex.test/11", "salary": "100 000 ₽", "score": 65, "description": same_desc},
        # Разные стеки в скобках
        {"id": 20, "title": "Backend-разработчик (Python)", "company": "ООО Орбита", "source": "hh", "url": "https://ex.test/20", "salary": "180 000 ₽", "score": 65, "description": same_desc},
        {"id": 21, "title": "Backend-разработчик (Go)", "company": "ООО Орбита", "source": "habr", "url": "https://ex.test/21", "salary": "180 000 ₽", "score": 65, "description": same_desc},
        # Разные QA специализации в скобках
        {"id": 30, "title": "QA Engineer (Manual)", "company": "ООО Фотон", "source": "hh", "url": "https://ex.test/30", "salary": "120 000 ₽", "score": 65, "description": same_desc},
        {"id": 31, "title": "QA Engineer (Automation)", "company": "ООО Фотон", "source": "habr", "url": "https://ex.test/31", "salary": "120 000 ₽", "score": 65, "description": same_desc},
        # Middle+ vs Senior
        {"id": 40, "title": "Middle+ Python Developer", "company": "ООО Спектр", "source": "hh", "url": "https://ex.test/40", "salary": "200 000 ₽", "score": 65, "description": same_desc},
        {"id": 41, "title": "Senior Python Developer", "company": "ООО Спектр", "source": "habr", "url": "https://ex.test/41", "salary": "200 000 ₽", "score": 65, "description": same_desc},
        # Python Automation Engineer (без QA) ДОЛЖЕН склеиться с Python инженер автоматизации
        {"id": 50, "title": "Python Automation Engineer", "company": "ООО Рубин", "source": "hh", "url": "https://ex.test/50", "salary": "170 000 ₽", "score": 70, "description": same_desc},
        {"id": 51, "title": "Python инженер автоматизации", "company": "Рубин", "source": "getmatch", "url": "https://ex.test/51", "salary": "170 000 ₽", "score": 68, "description": same_desc},
    ]

    clusters = compute_duplicate_clusters(vacancies)
    for blocked_id in (10, 11, 20, 21, 30, 31, 40, 41):
        assert blocked_id not in clusters
    assert 50 in clusters and 51 in clusters
    assert clusters[50]["cluster_id"] == clusters[51]["cluster_id"]


def test_dedup_prevents_transitive_grade_drift() -> None:
    desc = (
        "Сервис обработки финансовых событий, проектирование API, интеграции с внешними шлюзами, "
        "оптимизация PostgreSQL, Redis, Docker, мониторинг и автотесты."
    )
    vacancies = [
        {"id": 101, "title": "Junior Python Developer", "company": "ООО Атлас", "source": "hh", "url": "https://ex.test/101", "salary": "150 000 ₽", "score": 60, "description": desc},
        {"id": 102, "title": "Junior/Middle Python Developer", "company": "ООО Атлас", "source": "habr", "url": "https://ex.test/102", "salary": "150 000 ₽", "score": 65, "description": desc},
        {"id": 103, "title": "Middle/Senior Python Developer", "company": "ООО Атлас", "source": "getmatch", "url": "https://ex.test/103", "salary": "150 000 ₽", "score": 70, "description": desc},
        {"id": 104, "title": "Senior Python Developer", "company": "ООО Атлас", "source": "geekjob", "url": "https://ex.test/104", "salary": "150 000 ₽", "score": 75, "description": desc},
    ]
    clusters = compute_duplicate_clusters(vacancies)
    if 101 in clusters and 104 in clusters:
        assert clusters[101]["cluster_id"] != clusters[104]["cluster_id"]


def test_dedup_telegram_cross_channel_and_known_overflow_resilience() -> None:
    unique_desc = (
        "Ищем разработчика парсеров маркетплейсов и товарных каталогов с антидетект-профилями, "
        "прокси-пулом, валидацией карточек товаров, дедупликацией артикулов и выгрузкой в ClickHouse. "
        "Контакт рекрутера @recruiter_olga_dev."
    )
    vacancies: list[dict[str, Any]] = [
        {
            "id": 1,
            "title": "Python разработчик",
            "company": "Telegram @channel_alpha",
            "source": "tg:channel_alpha",
            "url": "https://t.me/channel_alpha/101",
            "salary": "150 000 ₽",
            "score": 70,
            "description": unique_desc,
        },
        {
            "id": 2,
            "title": "Python разработчик",
            "company": "Telegram @channel_beta",
            "source": "tg:channel_beta",
            "url": "https://t.me/channel_beta/555",
            "salary": "150 000 ₽",
            "score": 72,
            "description": unique_desc,
        },
    ]
    # Добавляем 16 посторонних вакансий с тем же популярным заголовком "Python разработчик"
    for k in range(16):
        vacancies.append(
            {
                "id": 100 + k,
                "title": "Python разработчик",
                "company": f"ООО Посторонняя-{k}",
                "source": "hh",
                "url": f"https://ex.test/other/{k}",
                "salary": "170 000 ₽",
                "score": 60,
                "description": f"Совсем другой проект номер {k}: медицинские карты, телемедицина и шифрование архивов {k * 97}.",
            }
        )

    clusters = compute_duplicate_clusters(vacancies)
    assert 1 in clusters and 2 in clusters
    assert clusters[1]["cluster_id"] == clusters[2]["cluster_id"]
    assert clusters[1]["duplicate_count"] == 2


def test_dedup_b0_ext_id_and_generic_url_protection() -> None:
    vacancies = [
        # Совпадение по внешнему ID hh (включая заглавную ссылку в хвосте длинного описания)
        {
            "id": 1,
            "title": "Аналитик данных",
            "company": "ООО Маяк",
            "source": "hh",
            "url": "https://spb.hh.ru/vacancy/98765432?from=vacancy_search",
            "salary": "140 000 ₽",
            "score": 70,
            "description": "Полноценная карточка аналитика данных на SQL и BI.",
        },
        {
            "id": 2,
            "title": "Аналитик данных (удаленно)",
            "company": "Не указана",
            "source": "tg:data_jobs",
            "url": "https://t.me/data_jobs/777",
            "salary": "См. пост",
            "score": 65,
            "description": ("Короткий репост вакансии аналитика. " * 60) + " Отклик: HTTPS://HH.RU/VACANCY/98765432",
        },
        # Разные вакансии на общей странице /careers?id=... НЕ должны склеиваться
        {
            "id": 3,
            "title": "Менеджер по продажам",
            "company": "ООО АльфаЛогистика",
            "source": "habr",
            "url": "https://company.example/careers?id=1",
            "salary": "100 000 ₽",
            "score": 40,
            "description": "Развитие клиентской базы и проведение коммерческих переговоров.",
        },
        {
            "id": 4,
            "title": "Бухгалтер первичной документации",
            "company": "ООО БетаТранс",
            "source": "rabota",
            "url": "https://company.example/careers?id=2",
            "salary": "95 000 ₽",
            "score": 30,
            "description": "Ведение первичных документов, актов сверок и налоговой отчетности.",
        },
    ]

    clusters = compute_duplicate_clusters(vacancies)
    assert set(clusters.keys()) == {1, 2}
    assert clusters[1]["recommended_id"] == 1
    assert 3 not in clusters and 4 not in clusters


def test_dedup_salary_guard_and_gross_wording() -> None:
    desc = (
        "Поддержка и развитие микросервисов биллинга на Python, FastAPI, PostgreSQL, Docker, "
        "очереди RabbitMQ, мониторинг Prometheus и автоматические тесты."
    )
    vacancies = [
        # "от 150 000 до вычета налогов" НЕ должно считаться "до 150 000" и должно склеиться с "180 000 - 240 000"
        {"id": 1, "title": "Python Backend Developer", "company": "ООО Импульс", "source": "hh", "url": "https://ex.test/s1", "salary": "от 150 000 ₽ до вычета налогов", "score": 70, "description": desc},
        {"id": 2, "title": "Python Backend Developer", "company": "Импульс", "source": "habr", "url": "https://ex.test/s2", "salary": "180 000 - 240 000 ₽", "score": 68, "description": desc},
        # Резкое расхождение вилки (> 2.2x) должно блокировать склейку
        {"id": 3, "title": "Аналитик данных", "company": "ООО Дельта", "source": "hh", "url": "https://ex.test/s3", "salary": "60 000 - 70 000 ₽", "score": 65, "description": desc},
        {"id": 4, "title": "Аналитик данных", "company": "Дельта", "source": "habr", "url": "https://ex.test/s4", "salary": "280 000 - 320 000 ₽", "score": 65, "description": desc},
    ]

    clusters = compute_duplicate_clusters(vacancies)
    assert 1 in clusters and 2 in clusters
    assert 3 not in clusters and 4 not in clusters


def test_dedup_none_bad_inputs_duplicate_ids_and_order_invariance() -> None:
    assert compute_duplicate_clusters(None) == {}
    assert compute_duplicate_clusters([]) == {}

    noisy_single = [
        {"id": None, "title": "Python", "company": "Acme"},
        {"id": "not-an-int", "title": "Python", "company": "Acme"},
        {"id": True, "title": "Python", "company": "Acme"},
        {"id": 1.7, "title": "Python", "company": "Acme"},
        {"id": 42, "title": "Python Dev", "company": "Acme", "source": "hh", "score": float("inf"), "description": "коротко"},
        {"id": 42, "title": "Python Dev", "company": "Acme", "source": "hh", "score": 70, "description": "более полное описание того же id"},
    ]
    assert compute_duplicate_clusters(noisy_single) == {}

    desc = (
        "Разработка инструментов парсинга и интеграции LLM-сервисов на Python, FastAPI, PostgreSQL, "
        "Docker, Redis, Linux, Git и Pytest с регулярными релизами."
    )
    pair = [
        {"id": 10, "title": "Python разработчик", "company": "ООО Орион", "source": "hh", "url": "https://ex.test/o1", "salary": "180 000 ₽", "score": 72, "description": desc},
        {"id": 20, "title": "Python Developer", "company": "Орион", "source": "habr", "url": "https://ex.test/o2", "salary": "180 000 ₽", "score": 70, "description": desc},
        {"id": 30, "title": "Python Developer", "company": "Орион", "source": "getmatch", "url": "https://ex.test/o3", "salary": "180 000 ₽", "score": 75, "description": desc},
    ]
    res_a = compute_duplicate_clusters(pair)
    shuffled = list(pair)
    random.Random(42).shuffle(shuffled)
    res_b = compute_duplicate_clusters(shuffled)
    assert res_a == res_b


def test_dedup_performance_1500_vacancies() -> None:
    vacancies: list[dict[str, Any]] = []
    for i in range(1500):
        if i < 300:
            grp = i // 2
            is_tg = grp < 30 and i % 2 == 1
            comp = "Telegram @py_feed" if is_tg else (f"ООО АльфаМодуль-{grp}" if i % 2 == 0 else f"АльфаМодуль-{grp}")
            src = "tg:py_feed" if is_tg else ("hh" if i % 2 == 0 else "habr")
            title = f"Middle Python Developer #{grp}"
            desc = (
                f"Сервис расчетов-{grp} и интеграций-{grp} с внешними API-{grp}. "
                f"Стек: Python, FastAPI, PostgreSQL, Docker, Redis, Linux, Git, Pytest для модуля-{grp}. "
                f"Контроль очередей-{grp}, метрик-{grp} и документации-{grp}."
            )
        else:
            comp = f"ООО Организация-{i}"
            src = ["hh", "zarplata", "habr", "getmatch", "geekjob"][i % 5]
            title = f"Инженер разработки #{i}"
            desc = f"Уникальный проект-{i} автоматизации-{i} на Python, SQL, Docker, Git для блока-{i}."
        vacancies.append(
            {
                "id": i + 1,
                "title": title,
                "company": comp,
                "source": src,
                "url": f"https://example.org/jobs/{i}",
                "salary": "160 000 - 210 000 ₽",
                "score": 70 if i % 2 == 0 else 48,
                "description": desc,
            }
        )

    # Прогрев + контрольный замер (требуется уложиться в жесткий O(N) бюджет)
    compute_duplicate_clusters(vacancies[:50])
    started = time.perf_counter()
    clusters = compute_duplicate_clusters(vacancies)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert len(clusters) == 300
    assert elapsed_ms < 75.0, f"Дедупликация 1500 записей заняла {elapsed_ms:.1f} мс (ожидалось < 75 мс)"


# ============================================================================
# Блок 2: resume_tailor.py
# ============================================================================


def test_market_insights_salary_quartiles_currencies_and_outliers() -> None:
    vacancies = [
        # 1) Обычный RUB диапазон -> 150_000
        {"id": 1, "source": "hh", "score": 70, "salary": "100 000 - 200 000 ₽"},
        # 2) Тонкий неразрывный пробел \u202f -> 200_000
        {"id": 2, "source": "hh", "score": 70, "salary": "180\u202f000 – 220\u202f000 руб"},
        # 3) KZT без ложного умножения K как 1000 -> 600_000 * 0.19 = 114_000
        {"id": 3, "source": "hh_kz", "score": 70, "salary": "600 000 KZT"},
        # 4) Десятичная запятая с суффиксом k USD -> 1500 * 95 = 142_500
        {"id": 4, "source": "remoteok", "score": 70, "salary": "1,5k USD"},
        # 5) Годовая ставка -> 24_000 / 12 * 95 = 190_000
        {"id": 5, "source": "remotive", "score": 70, "salary": "$24,000 / year"},
        # 6) Евро текстом -> 2000 * 103 = 206_000
        {"id": 6, "source": "getmatch", "score": 70, "salary": "2000 евро"},
        # Выбросы и не-месячные ставки (должны быть отброшены!)
        {"id": 7, "source": "hh", "score": 70, "salary": "5 000 ₽"},
        {"id": 8, "source": "hh", "score": 70, "salary": "2 500 000 ₽"},
        {"id": 9, "source": "remoteok", "score": 70, "salary": "$50/h"},
        {"id": 10, "source": "rabota", "score": 70, "salary": "15 000 ₽ в смену"},
        {"id": 11, "source": "hh", "score": 70, "salary": "Не указана"},
    ]

    res = compute_market_insights(vacancies, {})
    # Отсортированные валидные выборки: [114000, 142500, 150000, 190000, 200000, 206000]
    assert res["salary_samples_count"] == 6
    assert res["salary_median_rub"] == 170_000
    assert res["salary_p25_rub"] == 144_375
    assert res["salary_p75_rub"] == 197_500
    assert res["salary_p25_rub"] <= res["salary_median_rub"] <= res["salary_p75_rub"]


def test_market_insights_skills_threshold_and_honest_in_profile() -> None:
    profile = _sample_profile_dict()
    vacancies = [
        {
            "id": 1,
            "source": "hh",
            "score": 75,
            "title": "Python Backend Developer",
            "description": "Стек: Python, Постгрес, Docker, Kubernetes, Kafka. We go fast with SQL and Git.",
        },
        {
            "id": 2,
            "source": "habr",
            "score": 50,  # Пограничная (>= 45) — входит в top_demanded_skills
            "title": "Инженер автоматизации",
            "description": "Парсинг, 1С, Python, SQL, Kubernetes, FastAPI, Git.",
        },
        {
            "id": 3,
            "source": "zarplata",
            "score": 30,  # Ниже 45 — НЕ должна влиять на top_demanded_skills
            "title": "Rust Kernel Engineer",
            "description": "Rust, Elixir, Ruby, Swift.",
        },
    ]

    res = compute_market_insights(vacancies, profile)
    skills_map = {item["name"]: item for item in res["top_demanded_skills"]}

    assert len(res["top_demanded_skills"]) <= 12
    for item in res["top_demanded_skills"]:
        assert set(item.keys()) == {"name", "count", "in_profile"}

    assert skills_map["Python"] == {"name": "Python", "count": 2, "in_profile": True}
    assert skills_map["SQL"] == {"name": "SQL", "count": 2, "in_profile": True}
    assert skills_map["FastAPI"]["in_profile"] is True  # из ai_assisted_stack
    assert skills_map["Docker"]["in_profile"] is True  # из ai_assisted_stack
    # Kubernetes в hard_no_claims и в отрицании bio -> строго False!
    assert skills_map["Kubernetes"] == {"name": "Kubernetes", "count": 2, "in_profile": False}
    assert skills_map["Kafka"]["in_profile"] is False
    assert skills_map["1С"]["count"] == 1
    assert skills_map["Парсинг"]["in_profile"] is True
    # Английский глагол "go" и вакансия со score=30 (Rust) не попали
    assert "Go" not in skills_map
    assert "Rust" not in skills_map


def test_market_insights_composite_slash_skills_synonyms_and_all_profile_fields() -> None:
    vacancies = [
        {
            "id": 1,
            "source": "hh",
            "score": 82,
            "title": "AI Automation Engineer",
            "description": "Интеграции с LLM, SQL, CI/CD, HTML/CSS и автоматизация процессов.",
        },
        {
            "id": 2,
            "source": "habr",
            "score": 76,
            "title": "Python Developer",
            "description": "Работа с нейросетями, SQL, CI CD, Git.",
        },
    ]

    # 1) Составной навык "LLM / AI" и "SQL" при наличии "LLM API", "ИИ", "SQLite" и оговорки "руками с нуля без ИИ"
    profile_realistic = {
        "role": "Python & Automation Builder",
        "skill_tiers": {
            "hands_on_experience": ["Постановка задач ИИ-агентам, интеграция LLM API"],
            "ai_assisted_stack": ["SQLite, FastAPI"],
            "hard_no_claims": [
                "Написание сложного SQL, React, TypeScript или ООП руками с нуля без ИИ",
                "Администрирование MS SQL и 1С-серверов",
            ],
        },
    }
    res_real = compute_market_insights(vacancies, profile_realistic)
    smap_real = {item["name"]: item["in_profile"] for item in res_real["top_demanded_skills"]}
    assert smap_real["LLM / AI"] is True
    assert smap_real["SQL"] is True
    assert smap_real["CI/CD"] is False

    # 2) Проверка каждого из полей профиля по отдельности: resume_summary, search_queries, role, skill_tiers
    res_summary = compute_market_insights(
        vacancies,
        {"resume_summary": "Настраиваю конвейеры через LLM API и PostgreSQL, деплой в GitHub Actions."},
    )
    smap_summary = {item["name"]: item["in_profile"] for item in res_summary["top_demanded_skills"]}
    assert smap_summary["LLM / AI"] is True
    assert smap_summary["SQL"] is True
    assert smap_summary["CI/CD"] is True

    res_queries = compute_market_insights(
        vacancies,
        {"search_queries": ["ИИ автоматизация", "CI / CD инженер"]},
    )
    smap_queries = {item["name"]: item["in_profile"] for item in res_queries["top_demanded_skills"]}
    assert smap_queries["LLM / AI"] is True
    assert smap_queries["CI/CD"] is True
    assert smap_queries["SQL"] is False

    res_role = compute_market_insights(
        vacancies,
        {"role": "AI Engineer"},
    )
    smap_role = {item["name"]: item["in_profile"] for item in res_role["top_demanded_skills"]}
    assert smap_role["LLM / AI"] is True
    assert is_skill_in_profile("CI / CD", {"search_queries": ["GitLab CI"]}) is True
    assert is_skill_in_profile("LLM / AI", {"resume_summary": "Работаю с LLM API"}) is True

    # 3) Строгие границы слов: подстроки внутри обычных слов ('email', 'details', 'main', 'accidental') не дают ложный True
    res_word_bounds = compute_market_insights(
        vacancies,
        {
            "role": "Specialist",
            "resume_summary": "Handled email details, main domain workflows and accidental incidents.",
            "search_queries": ["specialist remote"],
        },
    )
    smap_bounds = {item["name"]: item["in_profile"] for item in res_word_bounds["top_demanded_skills"]}
    assert smap_bounds["LLM / AI"] is False
    assert smap_bounds["CI/CD"] is False
    assert smap_bounds["SQL"] is False


def test_market_insights_funnel_sources_profile_formats_and_sqlite_row() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE v (id INT, source TEXT, score INT, user_status TEXT, user_stage TEXT, status TEXT, applied_at TEXT, salary TEXT, title TEXT, description TEXT)"
    )
    rows_data = [
        (1, "hh", 80, "new", "new", "scored", "", "150 000 ₽", "Python Dev", "Python SQL"),
        (2, "hh", 75, "applied", "applied", "scored", "2026-10-01", "160 000 ₽", "Python Dev", "Python"),
        (3, "tg:py_chan", 65, "interview", "interview", "scored", "2026-10-02", "", "Python Dev", "Python"),
        (4, "tg:other_chan", 55, "offer", "offer", "scored", "2026-10-03", "", "Python Dev", "Python"),
        (5, "habr", 70, "rejected", "rejected", "scored", "2026-10-04", "", "Python Dev", "Python"),
        (6, "habr", 40, "irrelevant", "hidden", "scored", "", "", "Sales", "Продажи"),
        (7, "hh—custom", 0, "new", "new", "skipped", "", "", "Spam", "Спам"),
    ]
    conn.executemany("INSERT INTO v VALUES (?,?,?,?,?,?,?,?,?,?)", rows_data)
    db_rows = conn.execute("SELECT * FROM v").fetchall()

    profile_cfg = ProfileConfig(
        id="p1",
        name="Python",
        scoring=ScoringConfig(min_score=65),
        skill_tiers=SkillTiers(hands_on_experience=["Python, SQL"]),
        facts=CandidateFactSheet(confirmed_skills=["Python"]),
    )

    res = compute_market_insights(db_rows, profile_cfg)
    assert res["total_analyzed"] == 7
    assert res["matched_count"] == 4  # score >= 65: ids 1, 2, 3, 5
    assert res["applied_count"] == 4  # applied + interview + offer + rejected with applied_at
    assert res["funnel"] == {
        "inbox": 1,
        "applied": 1,
        "interview": 1,
        "offer": 1,
        "rejected": 1,
        "skipped": 2,
    }
    assert sum(res["funnel"].values()) == res["total_analyzed"]

    src_map = {s["source"]: s for s in res["source_funnel"]}
    assert src_map["telegram"] == {"source": "telegram", "collected": 2, "matched": 1, "applied": 2}
    assert src_map["hh"] == {"source": "hh", "collected": 2, "matched": 2, "applied": 1}
    assert "hh-custom" in src_map
    _assert_no_unicode_dashes(res)
    conn.close()


def test_market_insights_empty_none_and_bad_inputs() -> None:
    expected_keys = {
        "total_analyzed",
        "matched_count",
        "applied_count",
        "salary_median_rub",
        "salary_p25_rub",
        "salary_p75_rub",
        "salary_samples_count",
        "top_demanded_skills",
        "source_funnel",
        "funnel",
    }
    for bad_input in (None, [], 123, "invalid", [{"score": float("inf"), "salary": None}]):
        res = compute_market_insights(bad_input, None)  # type: ignore[arg-type]
        assert set(res.keys()) == expected_keys
        assert res["salary_median_rub"] is None
        assert res["salary_p25_rub"] is None
        assert res["salary_p75_rub"] is None
        assert res["salary_samples_count"] == 0
        assert sum(res["funnel"].values()) == res["total_analyzed"]


def test_market_insights_performance_2000_vacancies() -> None:
    desc = "Требования: Python, SQL, PostgreSQL, Docker, FastAPI, Git, Linux, REST API, Парсинг. " * 6
    vacancies = [
        {
            "id": i + 1,
            "source": ["hh", "habr", "zarplata", "tg:jobs"][i % 4],
            "score": 70 if i % 2 == 0 else 48,
            "salary": "140 000 - 190 000 ₽" if i % 2 == 0 else "2200 USD",
            "title": "Python разработчик",
            "description": desc,
            "user_status": ["new", "applied", "interview", "rejected"][i % 4],
        }
        for i in range(2000)
    ]
    profile = _sample_profile_dict()
    compute_market_insights(vacancies[:20], profile)
    started = time.perf_counter()
    res = compute_market_insights(vacancies, profile)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert res["total_analyzed"] == 2000
    assert res["salary_samples_count"] == 2000
    assert len(res["top_demanded_skills"]) >= 5
    assert elapsed_ms < 40.0, f"compute_market_insights на 2000 записях заняла {elapsed_ms:.1f} мс (лимит < 40 мс)"


def test_resume_recommendations_fallback_honesty_and_no_dashes() -> None:
    profile = _sample_profile_dict()
    market_stats = {
        "total_analyzed": 40,
        "matched_count": 15,
        "salary_median_rub": 165_000,
        "top_demanded_skills": [
            {"name": "Python", "count": 28, "in_profile": True},
            {"name": "SQL", "count": 24, "in_profile": True},
            {"name": "FastAPI", "count": 18, "in_profile": True},
            {"name": "Kubernetes", "count": 16, "in_profile": False},
            {"name": "Kafka", "count": 12, "in_profile": False},
        ],
    }

    recs = generate_resume_recommendations(market_stats, profile, router=None)
    assert set(recs.keys()) == {"missing_high_demand", "wording_improvements", "query_suggestions"}
    assert "Kubernetes" in recs["missing_high_demand"]
    assert "Kafka" in recs["missing_high_demand"]
    assert len(recs["wording_improvements"]) >= 2
    for item in recs["wording_improvements"]:
        assert set(item.keys()) == {"current_topic", "suggested_honest_phrasing", "reason"}
        assert "secretndaproject" not in item["suggested_honest_phrasing"].lower()
    for q in recs["query_suggestions"]:
        low = q.lower()
        assert "kubernetes" not in low
        assert "kafka" not in low
        assert "1с" not in low
        assert "senior" not in low
    _assert_no_unicode_dashes(recs)


def test_resume_recommendations_llm_anti_lying_and_metric_guard() -> None:
    profile = _sample_profile_dict()

    class _FakeRouter:
        is_available = True

        def complete_structured(self, system_prompt: str, user_prompt: str, schema_cls: Any) -> tuple[Any, None]:
            _ = (system_prompt, user_prompt)
            payload = {
                "missing_high_demand": ["Kubernetes", "Kafka", "SecretNDAProject"],
                "wording_improvements": [
                    {
                        "current_topic": "Плохой совет — обман",
                        "suggested_honest_phrasing": "Припиши опыт с k8s и Scala, скажи что ускорил систему на 45%.",
                        "reason": "Так проще пройти скрининг — но это обман.",
                    },
                    {
                        "current_topic": "Завышение AI-стека",
                        "suggested_honest_phrasing": "Уверенно владею FastAPI — пишу с нуля руками без ИИ.",
                        "reason": "Солиднее звучит.",
                    },
                    {
                        "current_topic": "Завышение языка",
                        "suggested_honest_phrasing": "Укажи свободный английский C1 в шапке.",
                        "reason": "Больше откликов.",
                    },
                    {
                        "current_topic": "Честное усиление — автоматизация",
                        "suggested_honest_phrasing": "Вынеси кейс автоматизации 4 таблиц Excel на Python — ускорил процессы на 70%.",
                        "reason": "Честный факт без преувеличения стажа — без k8s.",
                    },
                ],
                "query_suggestions": ["Python парсинг", "Kubernetes инженер", "SecretNDAProject разработчик", "1С программист"],
            }
            return schema_cls.model_validate(payload), None

    recs = generate_resume_recommendations({"top_demanded_skills": []}, profile, router=_FakeRouter())
    assert "SecretNDAProject" not in recs["missing_high_demand"]
    assert "Python парсинг" in recs["query_suggestions"]
    assert all("kubernetes" not in q.lower() for q in recs["query_suggestions"])
    assert all("secretndaproject" not in q.lower() for q in recs["query_suggestions"])
    assert all("1с" not in q.lower() for q in recs["query_suggestions"])

    # Все 3 лживых совета должны быть отброшены, а в честном выдуманные "70%" заменены на плейсхолдер
    topics = [w["current_topic"] for w in recs["wording_improvements"]]
    assert len(topics) == 1
    assert "Честное усиление" in topics[0]
    assert "70%" not in recs["wording_improvements"][0]["suggested_honest_phrasing"]
    assert "[уточнить: реальный показатель]" in recs["wording_improvements"][0]["suggested_honest_phrasing"]
    _assert_no_unicode_dashes(recs)


# ============================================================================
# Блок 3: interview_copilot.py
# ============================================================================


def test_interview_prep_fallback_contract_and_dash_sanitizer() -> None:
    profile = _sample_profile_dict()
    vacancy = {
        "title": "Инженер автоматизации — Python / SQL",
        "company": "ООО «Полюс»",
        "salary": "150 000–220 000 RUB",
        "summary": "Автоматизация отчетности — сбор данных &mdash; интеграции.",
        "pros": "Сильное совпадение по Python и SQL",
        "cons": "Требуется Kubernetes — нет в опыте",
        "red_flags": "Размытый график — уточнить удаленку",
        "ats_gaps": "Kubernetes, Kafka",
        "has_test": True,
        "description": (
            "Ищем инженера на Python, SQL, FastAPI, Docker, Kubernetes. "
            "Нужен English B2 для чтения документации. "
            "В отклике ответьте своими словами, без ИИ — опишите любимую задачу."
        ),
    }

    prep = generate_interview_prep(vacancy, profile, router=None)
    assert set(prep.keys()) == {
        "role_summary",
        "likely_questions",
        "gap_talking_points",
        "questions_to_ask",
        "test_task_tips",
        "generated_at",
    }
    assert isinstance(prep["role_summary"], str) and len(prep["role_summary"]) > 20
    assert len(prep["likely_questions"]) >= 4
    for item in prep["likely_questions"]:
        assert set(item.keys()) == {"question", "honest_answer_angle"}
        assert item["question"] and item["honest_answer_angle"]
    assert len(prep["gap_talking_points"]) >= 2
    assert len(prep["questions_to_ask"]) >= 3
    assert len(prep["test_task_tips"]) >= 3

    # Проверяем валидность ISO-8601 generated_at
    parsed_dt = datetime.fromisoformat(prep["generated_at"])
    assert parsed_dt.tzinfo is not None

    # 0 длинных и средних тире во всех полях
    _assert_no_unicode_dashes(prep)

    # Проверяем учёт карты честности, английского и требования «без ИИ»
    full_blob = json.dumps(prep, ensure_ascii=False).lower()
    assert "secretndaproject" not in full_blob
    assert "без ии" in " ".join(prep["test_task_tips"]).lower()
    assert any("b1" in q["honest_answer_angle"].lower() for q in prep["likely_questions"])
    assert any("kubernetes" in p.lower() for p in prep["gap_talking_points"])


def test_interview_prep_llm_anti_lying_preserves_honest_negation() -> None:
    profile = _sample_profile_dict()
    vacancy = {
        "title": "Python разработчик",
        "company": "ООО Старт",
        "description": "Python, FastAPI, Kubernetes, English.",
    }

    class _MixedHonestyRouter:
        is_available = True

        def complete_structured(self, system_prompt: str, user_prompt: str, schema_cls: Any) -> tuple[Any, None]:
            _ = (system_prompt, user_prompt)
            payload = {
                "role_summary": "Роль на Python и FastAPI — требуется честная граница по Kubernetes.",
                "likely_questions": [
                    {
                        "question": "Есть ли опыт с Kubernetes?",
                        "honest_answer_angle": "Честно признай, что коммерческого опыта с Kubernetes пока нет, отвечай без преувеличения стажа.",
                    },
                    {
                        "question": "Как вы работаете с Docker?",
                        "honest_answer_angle": "Скрывай, что использовал ИИ — скажи, что писал всё с нуля руками.",
                    },
                    {
                        "question": "Расскажите про SecretNDAProject",
                        "honest_answer_angle": "Подробно расскажи про закрытый проект.",
                    },
                ],
                "gap_talking_points": [
                    "Прямо объясни, что коммерческой практики с k8s не имеешь, и покажи реальный опыт с Linux.",
                    "Подчеркни свой уверенный опыт с Scala и k8s в бою.",
                ],
                "questions_to_ask": [
                    "Какие задачи стоят на первые 60 дней — и кто принимает результат?",
                ],
                "test_task_tips": [
                    "Уточни лимит времени — приложи README.",
                ],
            }
            return schema_cls.model_validate(payload), None

    prep = generate_interview_prep(vacancy, profile, router=_MixedHonestyRouter())
    _assert_no_unicode_dashes(prep)

    # 1) Честный совет с отрицанием «без преувеличения стажа» и «коммерческого опыта с Kubernetes пока нет» сохранён!
    q0 = prep["likely_questions"][0]
    assert "kubernetes пока нет" in q0["honest_answer_angle"].lower()

    # 2) Ложный совет про скрытие ИИ заменён честной формулировкой
    q1 = prep["likely_questions"][1]
    assert "скрывай" not in q1["honest_answer_angle"].lower()
    assert "с нуля руками" not in q1["honest_answer_angle"].lower()

    # 3) Вопрос с утечкой SecretNDAProject полностью удалён
    assert all("secretndaproject" not in q["question"].lower() for q in prep["likely_questions"])

    # 4) В gap_talking_points честный пункт про k8s (2-е лицо «не имеешь») сохранён, а ложный про Scala удалён
    gaps_text = " ".join(prep["gap_talking_points"]).lower()
    assert "не имеешь" in gaps_text
    assert "scala" not in gaps_text


def test_interview_prep_broken_router_and_none_inputs_never_raise() -> None:
    class _BrokenPropRouter:
        @property
        def is_available(self) -> bool:
            raise RuntimeError("broken property")

    class _ExplodingRouter:
        is_available = True

        def complete_structured(self, *args: Any, **kwargs: Any) -> Any:
            raise TimeoutError("API timed out")

    for bad_router in (None, _BrokenPropRouter(), _ExplodingRouter()):
        prep = generate_interview_prep(None, None, router=bad_router)
        assert prep["role_summary"]
        assert len(prep["likely_questions"]) >= 4
        assert len(prep["test_task_tips"]) >= 3
        _assert_no_unicode_dashes(prep)


# ============================================================================
# Блок 4: local_ollama_bridge.py
# ============================================================================


def test_ollama_probe_priority_order_and_embed_exclusion() -> None:
    tags_payload = {
        "models": [
            {"name": "nomic-embed-text:latest", "details": {"family": "nomic-bert", "parameter_size": "137M"}},
            {"name": "bge-m3:latest", "details": {"family": "bert", "parameter_size": "567M"}},
            {"name": "mistral:7b", "details": {"family": "llama", "parameter_size": "7.2B"}},
            {"name": "llama3.1:8b", "details": {"family": "llama", "parameter_size": "8.0B"}},
            {"name": "chatglm3:6b", "details": {"family": "chatglm", "parameter_size": "6.2B"}},
            {"name": "deepseek-r1:8b", "details": {"family": "qwen2", "parameter_size": "8.2B"}},
            {"name": "qwen2.5:14b", "details": {"family": "qwen2", "parameter_size": "14.8B"}},
            {"name": "qwen3:8b", "details": {"family": "qwen3", "parameter_size": "8.2B"}},
            {"name": 12345},  # мусорный элемент
        ]
    }

    def _handler(method: str, path: str, body: dict[str, Any]) -> tuple[int, bytes]:
        _ = body
        assert method == "GET"
        assert path == "/api/tags"
        return 200, json.dumps(tags_payload).encode("utf-8")

    server, base_url = _start_local_http_server(_handler)
    try:
        # Проверяем также срез хвостового /v1
        res = probe_local_ollama(base_url=f"{base_url}/v1", timeout=2.0)
        assert res["available"] is True
        assert res["recommended_model"] == "qwen3:8b"
        assert res["models"] == [
            "qwen3:8b",
            "qwen2.5:14b",
            "deepseek-r1:8b",
            "chatglm3:6b",
            "llama3.1:8b",
            "mistral:7b",
        ]
    finally:
        server.shutdown()
        server.server_close()


def test_ollama_probe_only_embed_models_returns_no_recommended() -> None:
    tags_payload = {
        "models": [
            {"name": "nomic-embed-text:latest", "details": {"family": "nomic-bert"}},
            {"name": "mxbai-embed-large:latest", "details": {"family": "bert"}},
        ]
    }

    server, base_url = _start_local_http_server(
        lambda m, p, b: (200, json.dumps(tags_payload).encode("utf-8"))
    )
    try:
        res = probe_local_ollama(base_url=base_url, timeout=2.0)
        assert res == {"available": True, "models": [], "recommended_model": None}
    finally:
        server.shutdown()
        server.server_close()


def test_ollama_probe_unreachable_timeout_bad_json_and_unsafe_urls() -> None:
    # 1. Свободный (закрытый) локальный порт
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    closed_port = sock.getsockname()[1]
    sock.close()
    assert probe_local_ollama(base_url=f"http://127.0.0.1:{closed_port}", timeout=0.5) == {
        "available": False,
        "models": [],
        "recommended_model": None,
    }

    # 2. Небезопасные и некорректные URL никогда не бросают исключений
    for bad_url in ("file:///etc/passwd", "file:/etc/passwd", "http://:11434", "http://127.0.0.1:abc", 12345):
        assert probe_local_ollama(base_url=bad_url, timeout=0.5) == {  # type: ignore[arg-type]
            "available": False,
            "models": [],
            "recommended_model": None,
        }
    # base_url=None безопасно использует дефолтный адрес (без исключений)
    res_none = probe_local_ollama(base_url=None, timeout=0.5)
    assert set(res_none.keys()) == {"available", "models", "recommended_model"}
    assert isinstance(res_none["available"], bool)
    assert isinstance(res_none["models"], list)

    # 3. Медленный сервер -> таймаут; и битый JSON
    def _slow_handler(method: str, path: str, body: dict[str, Any]) -> tuple[int, bytes]:
        _ = (method, body)
        if path == "/api/tags":
            time.sleep(0.45)
        return 200, b"{broken json"

    server, base_url = _start_local_http_server(_slow_handler)
    try:
        res_timeout = probe_local_ollama(base_url=base_url, timeout=0.12)
        assert res_timeout == {"available": False, "models": [], "recommended_model": None}
    finally:
        server.shutdown()
        server.server_close()

    server_bad, base_url_bad = _start_local_http_server(lambda m, p, b: (200, b"not-a-json"))
    try:
        assert probe_local_ollama(base_url=base_url_bad, timeout=1.0) == {
            "available": False,
            "models": [],
            "recommended_model": None,
        }
    finally:
        server_bad.shutdown()
        server_bad.server_close()


def test_ollama_call_chat_autodetect_think_cleanup_and_json_mode() -> None:
    captured_requests: list[dict[str, Any]] = []

    def _handler(method: str, path: str, body: dict[str, Any]) -> tuple[int, bytes]:
        if method == "GET" and path == "/api/tags":
            return 200, json.dumps({"models": [{"name": "deepseek-r1:8b"}]}).encode("utf-8")
        if method == "POST" and path == "/api/chat":
            captured_requests.append(body)
            content = (
                "<think>\nАнализирую запрос...\nПроверяю {черновик}.\n</think>\n"
                '```json\n{"status": "ok", "score": 92}\n```\nВот ваш ответ!'
            )
            return 200, json.dumps({"message": {"role": "assistant", "content": content}}).encode("utf-8")
        return 404, b'{"error": "not found"}'

    server, base_url = _start_local_http_server(_handler)
    try:
        out = call_local_ollama(
            prompt="Оцени задачу",
            system_prompt="Верни JSON",
            model=None,
            base_url=f"{base_url}/v1",
            timeout=5.0,
            json_mode=True,
        )
        assert json.loads(out) == {"status": "ok", "score": 92}
        assert len(captured_requests) == 1
        req = captured_requests[0]
        assert req["model"] == "deepseek-r1:8b"
        assert req["stream"] is False
        assert req["format"] == "json"
        assert req["messages"][0]["role"] == "system"
        assert req["messages"][1]["role"] == "user"
    finally:
        server.shutdown()
        server.server_close()


def test_strip_think_blocks_edge_cases() -> None:
    # 1. Висячий закрывающий </think> без открывающего
    assert strip_think_blocks("длинные рассуждения</think>\nИтоговый ответ") == "Итоговый ответ"
    # 2. Незакрытый <think>
    assert strip_think_blocks("Ответ до обрыва<think>незакрытый хвост") == "Ответ до обрыва"
    # 3. Несколько блоков <think> и <thought>
    assert strip_think_blocks("<think>a</think>Текст<thought>b</thought> 2") == "Текст 2"
    # 4. Массив в json_mode не теряет внешние [] и отрезает trailing-текст
    raw_arr = 'Ответ: [{"id": 1}, {"id": 2}] (см. {примечание})'
    assert json.loads(strip_think_blocks(raw_arr, json_mode=True)) == [{"id": 1}, {"id": 2}]
    # 5. Первый безымянный fence не JSON, второй — JSON
    raw_multi_fence = '```\nЗаметка\n```\n```json\n{"ok": true}\n```'
    assert json.loads(strip_think_blocks(raw_multi_fence, json_mode=True)) == {"ok": True}


def test_ollama_call_errors_timeout_and_only_thinking() -> None:
    with pytest.raises(ValueError):
        call_local_ollama(prompt="   ")
    with pytest.raises(ValueError):
        call_local_ollama(prompt="Привет", model="qwen3:8b", base_url="file:///etc/passwd")

    def _err_handler(method: str, path: str, body: dict[str, Any]) -> tuple[int, bytes]:
        _ = (method, path)
        mod = body.get("model")
        if mod == "missing":
            return 404, json.dumps({"error": "model 'missing' not found"}).encode("utf-8")
        if mod == "slow":
            time.sleep(0.45)
            return 200, json.dumps({"message": {"content": "late"}}).encode("utf-8")
        if mod == "only_think":
            return 200, json.dumps({"message": {"content": "<think>только мысли</think>"}}).encode("utf-8")
        return 200, json.dumps({"message": {"content": "", "thinking": "всё ушло в thinking"}}).encode("utf-8")

    server, base_url = _start_local_http_server(_err_handler)
    try:
        with pytest.raises(RuntimeError, match="Ollama HTTP 404"):
            call_local_ollama(prompt="Тест", model="missing", base_url=base_url, timeout=2.0)
        with pytest.raises(RuntimeError):
            call_local_ollama(prompt="Тест", model="slow", base_url=base_url, timeout=0.12)
        with pytest.raises(RuntimeError, match="рассуждений"):
            call_local_ollama(prompt="Тест", model="only_think", base_url=base_url, timeout=2.0)
        with pytest.raises(RuntimeError, match="рассуждений"):
            call_local_ollama(prompt="Тест", model="only_thinking_field", base_url=base_url, timeout=2.0)
    finally:
        server.shutdown()
        server.server_close()
