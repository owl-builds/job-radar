"""Выгрузка вакансий в CSV и оформленный Excel (.xlsx) с двумя листами (Вакансии + Сводка)."""

from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from job_radar.db import extract_audit_verdict

logger = logging.getLogger(__name__)

COLUMNS = [
    ("created_at", "Дата сбора", 19),
    ("profile_id", "Профиль", 16),
    ("score", "Оценка", 10),
    ("status", "Статус AI", 12),
    ("user_stage", "Этап", 12),
    ("source", "Источник", 16),
    ("title", "Вакансия", 36),
    ("company", "Компания", 22),
    ("salary", "Зарплата", 18),
    ("location", "Формат / город", 20),
    ("summary", "AI-выжимка", 40),
    ("pros", "Плюсы", 28),
    ("cons", "Нюансы", 28),
    ("red_flags", "Красные флаги", 24),
    ("ats_gaps", "ATS-подсказки", 28),
    ("contacts", "Контакты", 20),
    ("cover_letter", "Черновик письма", 46),
    ("url", "Ссылка", 34),
]

SUMMARY_COLUMNS = [
    ("source_group", "Источник", 18),
    ("total", "Всего в БД", 14),
    ("scored", "Оценено AI", 14),
    ("ai_errors", "Ошибки AI", 14),
    ("avg_score", "Средний балл", 16),
    ("max_score", "Макс. балл", 14),
    ("sent_tg", "Отправлено в TG", 18),
]


def export_csv(rows: list[dict[str, Any]], output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=";")
        writer.writerow([label for _, label, _ in COLUMNS])
        for row in rows:
            writer.writerow([row.get(key, "") for key, _, _ in COLUMNS])
    logger.info("CSV-отчёт обновлён: %s (%d строк)", output_path, len(rows))
    return output_path


def export_excel(
    rows: list[dict[str, Any]],
    output_path: Path,
    source_summary: list[dict[str, Any]] | None = None,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Вакансии"

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    green_fill = PatternFill(start_color="D9EAD3", end_color="D9EAD3", fill_type="solid")
    yellow_fill = PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid")
    red_fill = PatternFill(start_color="F4CCCC", end_color="F4CCCC", fill_type="solid")
    gray_fill = PatternFill(start_color="EFEFEF", end_color="EFEFEF", fill_type="solid")

    for col_idx, (_, label, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.row_dimensions[1].height = 26
    ws.freeze_panes = "A2"

    for row_idx, row in enumerate(rows, start=2):
        score = int(row.get("score", 0))
        status = str(row.get("status", "scored"))
        for col_idx, (key, _, _) in enumerate(COLUMNS, start=1):
            val = row.get(key, "")
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.alignment = Alignment(vertical="top", wrap_text=True)

            if key == "score":
                cell.alignment = Alignment(horizontal="center", vertical="top")
                cell.font = Font(bold=True)
                if status == "ai_error":
                    cell.fill = red_fill
                elif score >= 80:
                    cell.fill = green_fill
                elif score >= 65:
                    cell.fill = yellow_fill
                else:
                    cell.fill = gray_fill
            elif key == "red_flags" and str(val).strip():
                cell.fill = red_fill
            elif key == "url" and str(val).startswith("http"):
                cell.hyperlink = str(val)
                cell.font = Font(color="0563C1", underline="single")

    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(1, len(rows) + 1)}"

    # Второй лист: агрегированная сводка по источникам
    ws_sum = wb.create_sheet(title="Сводка")
    for col_idx, (_, label, width) in enumerate(SUMMARY_COLUMNS, start=1):
        cell = ws_sum.cell(row=1, column=col_idx, value=label)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws_sum.column_dimensions[get_column_letter(col_idx)].width = width
    ws_sum.row_dimensions[1].height = 24
    ws_sum.freeze_panes = "A2"

    for row_idx, srow in enumerate(source_summary or [], start=2):
        for col_idx, (key, _, _) in enumerate(SUMMARY_COLUMNS, start=1):
            cell = ws_sum.cell(row=row_idx, column=col_idx, value=srow.get(key, 0))
            cell.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")

    wb.save(output_path)
    logger.info("Excel-отчёт обновлён: %s (%d строк)", output_path, len(rows))
    return output_path


def export_json(rows: list[dict[str, Any]], output_path: Path) -> Path:
    """Сохраняет полные оценённые карточки вакансий в UTF-8 JSON (в т.ч. для вкладки GUI)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    normalized: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item.setdefault("user_status", "new")
        item.setdefault("feedback_reason", "")
        item.setdefault("dialog_log", "")
        item.setdefault("user_notes", "")
        item.setdefault("description", "")
        item.setdefault("contacts", "")
        item.setdefault("summary", "")
        item.setdefault("pros", "")
        item.setdefault("cons", "")
        item.setdefault("red_flags", "")
        item.setdefault("ats_gaps", "")
        item.setdefault("cover_letter", "")
        raw_audit = item.get("deep_audit_json")
        if isinstance(raw_audit, dict):
            item["deep_audit_json"] = json.dumps(raw_audit, ensure_ascii=False)
        else:
            item["deep_audit_json"] = str(raw_audit or "")
        item["audit_verdict"] = extract_audit_verdict(item["deep_audit_json"]) or str(item.get("audit_verdict") or "")
        normalized.append(item)
    output_path.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("JSON-отчёт обновлён: %s (%d записей)", output_path, len(normalized))
    return output_path
