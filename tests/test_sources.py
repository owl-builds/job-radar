"""Тесты парсеров источников (на локальных HTML/JSON фикстурах) и файлового экспортера."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import load_workbook

from job_radar.exporters.file_exporter import export_csv, export_excel
from job_radar.normalization import compile_keyword_patterns
from job_radar.sources.base import Vacancy, apply_json_ld_to_vacancy, extract_json_ld_job_posting
from job_radar.sources.hh import HHSource, _build_query_plan, _extract_ssr_work_format
from job_radar.sources.remotive import parse_remotive_payload
from job_radar.sources.telegram_channels import parse_telegram_channel_html


def test_hh_ssr_template_parser_and_fulltext_plan() -> None:
    payload = {
        "vacancySearchResult": {
            "vacancies": [
                {"vacancyId": "777", "name": "Python AI Engineer", "company": {"name": "TechCo"}}
            ]
        }
    }
    html = f'<html><body><template id="HH-Lux-InitialState">{json.dumps(payload)}</template></body></html>'
    items = HHSource._parse_ssr_html(html)
    assert len(items) == 1
    assert items[0]["vacancyId"] == "777"

    plan = _build_query_plan(["Python"], ["Cursor", "n8n"])
    assert plan == [("Python", True), ("Cursor", False), ("n8n", False)]
    assert _extract_ssr_work_format({"workFormats": [{"name": "Удалённо"}]}) == "Удалённо"
    assert _extract_ssr_work_format({"workFormats": [{"name": "Гибрид"}]}) == "Гибрид"


def test_json_ld_job_posting_hydration() -> None:
    jp = {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": "Python Developer",
        "description": "<p>Пишем <b>FastAPI</b> и AI-пайплайны. Писать @hr_team</p>",
        "datePosted": "2026-05-18",
        "hiringOrganization": {"@type": "Organization", "name": "ООО ДатаЛаб"},
        "baseSalary": {
            "@type": "MonetaryAmount",
            "currency": "RUB",
            "value": {"@type": "QuantitativeValue", "minValue": 180000, "maxValue": 240000},
        },
        "jobLocation": {"@type": "Place", "address": {"addressLocality": "Москва"}},
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(jp)}</script></head></html>'
    vac = Vacancy(source="rabota", external_id="42", title="Python Developer", company="Не указана", url="https://www.rabota.ru/vacancy/42/")
    parsed = extract_json_ld_job_posting(html)
    assert parsed is not None
    apply_json_ld_to_vacancy(vac, parsed, {"RUB": 1.0})
    assert vac.company == "ООО ДатаЛаб"
    assert vac.salary_min_norm == 180000
    assert vac.salary_max_norm == 240000
    assert "FastAPI" in vac.description
    assert vac.published_at == "2026-05-18"


def test_telegram_channel_parser_preserves_embedded_links_and_filters_age() -> None:
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    html = f"""
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="job_python/101">
        <div class="tgme_widget_message_text">
          Ищем Python / AI разработчика на удалёнку, вилка от 180 000 ₽.
          <a href="https://forms.gle/apply123">Откликнуться здесь</a>, контакт @hr_kate
        </div>
        <time datetime="{now_iso}"></time>
      </div>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="job_python/102">
        <div class="tgme_widget_message_text">
          #резюме Привет, меня зовут Иван, ищу работу Python разработчиком на удалёнку, 200 000 ₽.
        </div>
        <time datetime="{now_iso}"></time>
      </div>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="job_python/50">
        <div class="tgme_widget_message_text">
          Старая вакансия Python от 2020 года, зарплата 100 000 ₽.
        </div>
        <time datetime="2020-01-01T10:00:00+00:00"></time>
      </div>
    </div>
    """
    compiled = compile_keyword_patterns(["python", "ai"])
    vacs = parse_telegram_channel_html(
        channel="job_python",
        html_text=html,
        compiled_keywords=compiled,
        job_markers=("ищем", "ваканс", "₽"),
        max_age_days=14,
        currency_rates={"RUB": 1.0},
    )
    assert len(vacs) == 1
    assert vacs[0].external_id == "job_python_101"
    assert "https://forms.gle/apply123" in vacs[0].description
    assert vacs[0].salary_min_norm == 180000


def test_remotive_payload_parser() -> None:
    payload = {
        "jobs": [
            {
                "id": 1001,
                "title": "AI Automation Engineer (Python)",
                "company_name": "GlobalTech",
                "tags": ["python", "llm"],
                "description": "<p>Build LLM agents</p>",
                "salary": "$4,000 - $5,000",
                "candidate_required_location": "Worldwide",
                "publication_date": "2026-05-19T08:00:00",
                "url": "https://remotive.com/remote-jobs/1001",
            },
            {
                "id": 1002,
                "title": "Account Executive",
                "company_name": "SalesCo",
                "tags": ["sales"],
                "description": "<p>B2B sales</p>",
                "salary": "$3,000",
            },
        ]
    }
    vacs = parse_remotive_payload(payload, keywords=["python", "llm"], max_items=10, currency_rates={"USD": 100.0})
    assert len(vacs) == 1
    assert vacs[0].company == "GlobalTech"
    assert vacs[0].salary_min_norm == 400000


def test_excel_and_csv_export_two_sheets(tmp_path: Path) -> None:
    rows = [
        {
            "created_at": "2026-05-19 12:00",
            "profile_id": "default",
            "score": 88,
            "status": "scored",
            "user_stage": "new",
            "source": "hh",
            "title": "Python AI Dev",
            "company": "TechCo",
            "salary": "от 180 000 RUB",
            "location": "Удалённо",
            "summary": "AI пайплайны",
            "pros": "Python",
            "cons": "—",
            "red_flags": "",
            "ats_gaps": "Добавить Docker",
            "contacts": "@hr_test",
            "cover_letter": "Привет!",
            "url": "https://hh.ru/vacancy/1",
        }
    ]
    summary = [{"source_group": "hh", "total": 1, "scored": 1, "ai_errors": 0, "avg_score": 88.0, "max_score": 88, "sent_tg": 1}]
    csv_path = export_csv(rows, tmp_path / "out.csv")
    xlsx_path = export_excel(rows, tmp_path / "out.xlsx", source_summary=summary)

    assert csv_path.exists()
    wb = load_workbook(xlsx_path)
    assert wb.sheetnames == ["Вакансии", "Сводка"]
    assert wb["Вакансии"]["G2"].value == "Python AI Dev"
    assert wb["Сводка"]["A2"].value == "hh"
