"""Тесты нормализации, fuzzy-дедупликации, парсинга зарплат, контактов и дат."""

from __future__ import annotations

from datetime import datetime, timezone

from job_radar.normalization import (
    extract_contacts,
    is_blacklisted_company,
    is_fuzzy_duplicate,
    is_real_company,
    is_too_old,
    is_wrong_city_office,
    make_fingerprint,
    matches_min_salary,
    normalize_company,
    normalize_title,
    parse_published_at,
    parse_salary_range,
)


def test_company_and_title_normalization_and_fingerprint() -> None:
    assert normalize_company('ООО "Яндекс Технологии"') == "яндекс технологии"
    assert normalize_company("Acme Corp LLC") == "acme"
    assert not is_real_company("См. Работа.ру")
    assert not is_real_company("Telegram @job_python")

    assert normalize_title("Python разработчик (удалённо)") == "python разработчик"
    fp1 = make_fingerprint("Python-разработчик (Remote)", 'ООО "Яндекс"')
    fp2 = make_fingerprint("Python разработчик (удалённо)", "Яндекс")
    assert fp1 == fp2


def test_fuzzy_dedup_catches_near_duplicates_and_avoids_false_positives() -> None:
    existing = [
        (normalize_title("Python Backend Developer (FastAPI)"), normalize_company("ООО Тинькофф")),
    ]
    assert is_fuzzy_duplicate("Backend Python Developer FastAPI", "АО Тинькофф", existing, threshold=85)
    # Другая компания — не дубль
    assert not is_fuzzy_duplicate("Backend Python Developer FastAPI", "Озон", existing, threshold=85)
    # Без компании — не склеиваем
    assert not is_fuzzy_duplicate("Backend Python Developer FastAPI", "Не указана", existing, threshold=85)


def test_salary_parsing_and_currency_conversion() -> None:
    rates = {"RUB": 1.0, "KZT": 0.2, "USD": 100.0, "EUR": 110.0}

    p_rub = parse_salary_range("от 120 000 до 180 000 ₽", rates=rates)
    assert p_rub.currency == "RUB"
    assert p_rub.min_rub == 120000
    assert p_rub.max_rub == 180000

    p_usd = parse_salary_range("$2,500 - $3,500", rates=rates)
    assert p_usd.currency == "USD"
    assert p_usd.min_rub == 250000
    assert p_usd.max_rub == 350000

    p_kzt = parse_salary_range("от 500 000 ₸", rates=rates)
    assert p_kzt.currency == "KZT"
    assert p_kzt.min_rub == 100000

    p_k = parse_salary_range("150k - 200k руб", rates=rates)
    assert p_k.min_rub == 150000
    assert p_k.max_rub == 200000

    assert matches_min_salary(p_rub, min_salary=150000, salary_currency="RUB", rates=rates)
    assert not matches_min_salary(p_kzt, min_salary=150000, salary_currency="RUB", rates=rates)
    # Вакансия без указанной ЗП не отсеивается
    p_empty = parse_salary_range("Не указана", rates=rates)
    assert matches_min_salary(p_empty, min_salary=150000, salary_currency="RUB", rates=rates)


def test_extract_contacts_all_sources_and_forms() -> None:
    text = (
        "Пишите в TG @hr_alice или https://t.me/recruiter_bob, также ждём резюме на jobs@startup.io "
        "или заполните форму https://forms.gle/abc123XYZ. "
        "Наш канал @job_python и бот @my_helper_bot."
    )
    contacts = extract_contacts(text, own_channel="@job_python")
    assert "@hr_alice" in contacts
    assert "@recruiter_bob" in contacts
    assert "jobs@startup.io" in contacts
    assert "https://forms.gle/abc123XYZ" in contacts
    # Домен почты @startup не должен превращаться в фейковый Telegram-ник
    assert "@startup" not in contacts
    assert "@job_python" not in contacts
    assert "@my_helper_bot" not in contacts


def test_universal_geo_filter_allowed_cities_and_remote() -> None:
    long_office = "Требуется разработчик в офис на полный день. " + ("Обязанности и задачи команды. " * 15)
    # 1. Чужой город без удалёнки — отсекается, если заданы allowed_office_cities
    assert is_wrong_city_office("Москва", "Python Dev", long_office, allowed_office_cities=["Алматы"])
    # 2. Разрешённый город — проходит
    assert not is_wrong_city_office("Алматы", "Python Dev", long_office, allowed_office_cities=["Алматы"])
    # 3. Удалёнка в любом городе — всегда проходит
    assert not is_wrong_city_office("Москва", "Python Dev", long_office + " Возможна удалёнка.", allowed_office_cities=["Алматы"])
    # 4. Если гео-фильтр не настроен (remote_only=False и allowed_office_cities=[]) — ничего не режет
    assert not is_wrong_city_office("Москва", "Python Dev", long_office, allowed_office_cities=[], remote_only=False)


def test_blacklist_and_dates() -> None:
    assert is_blacklisted_company('ООО "Рога и Копыта"', ["Рога и Копыта"])
    assert not is_blacklisted_company("Яндекс", ["Рога и Копыта"])

    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    assert parse_published_at("2026-05-19T10:00:00+0300") is not None
    assert parse_published_at("Mon, 18 May 2026 09:00:00 +0300") is not None
    assert not is_too_old("2026-05-15T10:00:00Z", max_age_days=10, now=now)
    assert is_too_old("2026-04-01T10:00:00Z", max_age_days=14, now=now)
    assert not is_too_old("", max_age_days=14, now=now)
