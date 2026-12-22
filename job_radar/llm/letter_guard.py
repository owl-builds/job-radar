"""Программный стоп-фильтр нарушений честности, второй проход «Редактор-чистильщик» и санитайзер сверки."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, field_validator

from job_radar.config_schema import ProfileConfig

logger = logging.getLogger(__name__)


# Паттерны в тексте вакансии, требующие ответа от руки без ИИ
_HUMAN_ONLY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:напиш(?:и|ите)|ответь(?:те)?|расскаж(?:и|ите))[^.\n!?]{0,45}?\bбез\s+(?:помощи\s+|использования\s+)?(?:ии|нейросет\w*|chatgpt|gpt|ai)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bсам(?:и|остоятельно)?\s*,?\s*без\s+(?:помощи\s+|использования\s+)?(?:ии|нейросет\w*|chatgpt|gpt|ai)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bне\s+используй(?:те)?\s+(?:ии|нейросет\w*|chatgpt|gpt|ai)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bсвоими\s+словами\s*,?\s*без\s+(?:ии|нейросет\w*|ai)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bбез\s+(?:использования\s+|помощи\s+)?(?:ии|нейросет\w*)\s*[:—\-]\s*[^.\n]{4,100}",
        re.IGNORECASE,
    ),
)

_MANUAL_PLACEHOLDER_RE = re.compile(r"\[\s*НАПИСАТЬ\s+ОТ\s+РУКИ", re.IGNORECASE)

# Широкий паттерн email, включающий кириллические/не-ASCII символы (ловит галлюцинации вроде user.namе@example.ru)
_ANY_EMAIL_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё0-9._%+-])"
    r"[A-Za-zА-Яа-яЁё0-9._%+-]+@[A-Za-zА-Яа-яЁё0-9.-]+\.[A-Za-zА-Яа-яЁё]{2,}"
    r"(?![A-Za-zА-Яа-яЁё0-9_%+-]|\.[A-Za-zА-Яа-яЁё0-9])"
)
_ASCII_EMAIL_FULL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

# Запрос указать email, зарплатные ожидания или телефон/WhatsApp в тексте вакансии или чек-листе
_EMAIL_REQUEST_RE = re.compile(
    r"(?:"
    r"(?:укаж(?:и|ите)|напиш(?:и|ите)|пришл(?:и|ите)|оставь(?:те)?|добавь(?:те)?|указывать)"
    r"[^.\n!?]{0,45}?(?:электронн\w*\s+почт\w*|почт[уы]|e-?mail|email)"
    r"|"
    r"(?:электронн\w*\s+почт\w*|e-?mail|email)[^.\n!?]{0,30}?(?:в\s+отклике|в\s+письме|обязательно)"
    r")",
    re.IGNORECASE,
)

_SALARY_REQUEST_RE = re.compile(
    r"(?:"
    r"(?:укаж(?:и|ите)|напиш(?:и|ите)|сообщ(?:и|ите)|озвучь(?:те)?|добавь(?:те)?|назов(?:и|ите))"
    r"[^.\n!?]{0,55}?(?:зарплатн\w*\s+ожидани\w*|ожидани\w*\s+по\s+(?:зп|з/п|зарплат\w*|доход\w*|оплат\w*)|желаем\w*\s+(?:зп|з/п|зарплат\w*|доход\w*|уров\w*\s+дохода)|финансов\w*\s+ожидани\w*|вилку\s+по\s+зп|salary\s+expectations?)"
    r"|(?:зарплатн\w*\s+ожидани\w*|желаем\w*\s+(?:зп|з/п|зарплат\w*)|ожидани\w*\s+по\s+(?:зп|з/п|доход\w*)|salary\s+expectations?)\s*(?:в\s+отклике|в\s+письме|обязательно|\?)"
    r")",
    re.IGNORECASE,
)

_PHONE_REQUEST_RE = re.compile(
    r"(?:"
    r"(?:укаж(?:и|ите)|напиш(?:и|ите)|пришл(?:и|ите)|оставь(?:те)?|добавь(?:те)?)"
    r"[^.\n!?]{0,45}?(?:номер\s+телефон\w*|телефон\w*|whatsapp|ватсап\w*|вотсап\w*|моб(?:ильный)?\s+номер)"
    r"|(?:номер\s+телефон\w*|телефон|whatsapp|ватсап\w*)[^.\n!?]{0,30}?(?:в\s+отклике|в\s+письме|для\s+связи\s+обязательно)"
    r")",
    re.IGNORECASE,
)

# Поиск непрошеных упоминаний зарплаты, телефонов/WhatsApp и URL в черновике письма
_UNSOLICITED_SALARY_LINE_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?(?:ориентир\s+по\s+(?:зп|з/п|зарплат\w*|доход\w*)|зарплатн\w*\s+ожидани\w*|ожидани\w*\s+по\s+(?:зп|з/п|зарплат\w*|доход\w*)|желаем\w*\s+(?:зп|з/п|зарплат\w*|доход\w*))\s*[:\-–—].*$",
    re.IGNORECASE | re.MULTILINE,
)
_UNSOLICITED_SALARY_INLINE_RE = re.compile(
    r"(?:ориентир\s+по\s+(?:зп|з/п|зарплат\w*|доход\w*)|зарплатн\w*\s+ожидани\w*|ожидани\w*\s+по\s+(?:зп|з/п|зарплат\w*|доход\w*)|желаем\w*\s+(?:зп|з/п|зарплат\w*|доход\w*)|рассчитываю\s+на\s+\d[\d\s]{2,10}\s*(?:₽|руб|k|к|usd|\$|€))",
    re.IGNORECASE,
)
_PHONE_NUMBER_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s\-()]*(?:\d[\s\-()]*){8,12}|\b8[\s\-()]*(?:\(?\d{3}\)?[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}))(?!\d)"
)
_WHATSAPP_LINE_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?(?:whatsapp|ватсап|вотсап|телефон|тел\.?|моб\.?|phone|контакт\s+whatsapp(?:\s*/\s*телефон)?)\s*[:\-–—].*$",
    re.IGNORECASE | re.MULTILINE,
)
_WHATSAPP_INLINE_RE = re.compile(
    r"(?:[,;|·]\s*)?(?:whatsapp|ватсап|вотсап|телефон|тел\.?)\s*[:\-–—]?\s*(?:\+?\d[\d\s\-()]{7,18})",
    re.IGNORECASE,
)
_URL_IN_LETTER_RE = re.compile(
    r"(?:https?://[^\s<>\"')\]\},;]+|(?:github\.com|gitlab\.com|bitbucket\.org)/[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*)",
    re.IGNORECASE,
)

# Нереалистичные обещания сроков или выдача пет-проекта за готовый коммерческий продукт
_UNREALISTIC_PROMISE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Нереалистичное обещание сроков реализации",
        re.compile(
            r"\b(?:соберу|сделаю|реализую|запущу)\s+(?:всё|полностью|готовый\s+продукт|весь\s+проект)?\s*за\s+(?:1\s*день|один\s+день|пару\s+часов|несколько\s+часов|вечер)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Завышение статуса пет-проекта до готового коммерческого решения",
        re.compile(
            r"\b(?:готовое\s+коммерческое\s+решение|готовый\s+enterprise[\s-]?продукт|полноценный\s+коммерческий\s+продакшн)\b",
            re.IGNORECASE,
        ),
    ),
)

# Частые опечатки LLM в русском тексте (строка -> исправление)
_COMMON_LLM_TYPOS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bДоводжу\b"), "Довожу"),
    (re.compile(r"\bдоводжу\b"), "довожу"),
    (re.compile(r"\bAntigraded\b", re.IGNORECASE), "Antigravity"),
    (re.compile(r"\b(?:со|с)\s+стеклом\b", re.IGNORECASE), "со стеком"),
    (re.compile(r"\bпроэкт([а-яё]*)\b"), r"проект\1"),
    (re.compile(r"\bПроэкт([а-яё]*)\b"), r"Проект\1"),
    (re.compile(r"\bбизнесс([а-яё]*)\b"), r"бизнес\1"),
    (re.compile(r"\bв\s+течении\s+(?:дня|недели|месяца|года|нескольких|\d+)\b", re.IGNORECASE), lambda m: m.group(0).replace("течении", "течение").replace("Течении", "Течение")),  # type: ignore[arg-type]
)

# Заглушки вида [НАПИСАТЬ ОТ РУКИ: ...], [УКАЗАТЬ_EMAIL], [уточнить: ...], [ссылка...]
_PLACEHOLDER_RE = re.compile(
    r"\[(?:"
    r"(?:НАПИСАТЬ|УКАЗАТЬ|ВСТАВИТЬ|ДОПИСАТЬ|УТОЧНИТЬ|ЗАПОЛНИТЬ|ССЫЛК\w*|EMAIL|ТЕЛЕФОН|КОНТАКТ\w*)[^\]]{0,160}"
    r"|[А-ЯЁA-Z_]{4,}(?:[:\s][^\]]{0,140})?"
    r")\]",
    re.IGNORECASE,
)

# Завышение уровня английского в письме при более низком уровне в profile.languages
_FLUENT_EN_CLAIM_RE = re.compile(
    r"(?:"
    r"свободн(?:о|ый|ым|ое)\s+(?:владе\w*|чита\w*|понима\w*|обща\w*|разговарива\w*|говор\w*)[^.\n]{0,45}?(?:английск\w*|english|тех\w*\s*док\w*)"
    r"|(?:английск\w*|english)[^.\n]{0,30}?(?:свободн\w*|fluent|native|\bc1\b|\bc2\b|без\s+переводчик\w*)"
    r"|\b(?:fluent|native)\s+english\b"
    r")",
    re.IGNORECASE,
)

# Детерминированные правила стоп-фильтра (метка нарушения -> regex)
_FORBIDDEN_ROLE_AND_HYPE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Запрещённая роль/слово «архитектор»",
        re.compile(r"\bархитектор\w*", re.IGNORECASE),
    ),
    (
        "Запрещённый пафос «проектирую/проектировал архитектуру»",
        re.compile(r"\b(?:самостоятельно\s+)?проектир\w*\s+(?:всю\s+|сложн\w*\s+)?архитектур\w*", re.IGNORECASE),
    ),
    (
        "Запрещённый пафос «проектировал я сам»",
        re.compile(r"\b(?:проектировал\w*\s+(?:я\s+)?сам\w*|сам\w*\s+проектировал\w*)", re.IGNORECASE),
    ),
    (
        "Запрещённая роль «гарант качества»",
        re.compile(r"\bгарант\w*\s+качеств\w*", re.IGNORECASE),
    ),
    (
        "Запрещённая роль «код-ревьюер»",
        re.compile(r"\bкод[\s-]?ревьюер\w*", re.IGNORECASE),
    ),
    (
        "Запрещённое преувеличение «сильная база»",
        re.compile(r"\bсильн(?:ая|ой|ую|ые|ым)\s+баз(?:а|ой|у|ы|е)\b", re.IGNORECASE),
    ),
    (
        "Запрещённое преувеличение «уверенно владею <стек>»",
        re.compile(
            r"\bуверенн(?:о|ый|ая|ое|ые)\s+(?:владе\w*|опыт\w*|знани\w*|пиш\w*|работа\w*)[^.\n]{0,45}?"
            r"\b(?:typescript|ts|react|next(?:\.js)?|python|fastapi|node(?:\.js)?|javascript|js|sql)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Запрещённое преувеличение «<стек> — уверенное владение/опыт»",
        re.compile(
            r"\b(?:typescript|react|next(?:\.js)?|python|fastapi|node(?:\.js)?)\b[^.\n]{0,30}?"
            r"\bуверенн(?:о|ый|ая|ое|ые)\s+(?:владе\w*|опыт\w*|знани\w*)",
            re.IGNORECASE,
        ),
    ),
    (
        "Запрещённое преувеличение «в совершенстве»",
        re.compile(r"\bв\s+совершенств[еа]\b", re.IGNORECASE),
    ),
    (
        "Запрещённый штамп «на гребне волны»",
        re.compile(r"\bна\s+(?:самом\s+)?гребн\w*\s+волн\w*", re.IGNORECASE),
    ),
    (
        "Запрещённый пафос «пишу с нуля руками»",
        re.compile(r"\b(?:пишу|писал\w*)\s+с\s+нуля\s+руками\b", re.IGNORECASE),
    ),
    (
        "Запрещённый штамп «быстро итерировать функционал»",
        re.compile(r"\bбыстро\s+итерир\w*\s+функционал\w*", re.IGNORECASE),
    ),
    (
        "Запрещённый канцелярский штамп «меня заинтересовала вакансия»",
        re.compile(r"\bменя\s+заинтересовал[аои]?\s+(?:ваша\s+)?ваканси\w*", re.IGNORECASE),
    ),
    (
        "Запрещённый штамп «готов усилить вашу команду / буду рад внести вклад»",
        re.compile(r"\b(?:готов\s+усилить\s+вашу\s+команд\w*|буду\s+рад\s+внести\s+вклад)\b", re.IGNORECASE),
    ),
    (
        "Ложное заявление о продакшене для портфолийного проекта",
        re.compile(r"\bпроект\s+находится\s+в\s+продакшен\w*", re.IGNORECASE),
    ),
)

_COMMERCIAL_DEV_CLAIM_RE = re.compile(
    r"\bкоммерческ\w*\s+опыт\w*\s+(?:в\s+|веб[\s-]?)?разработк\w*",
    re.IGNORECASE,
)
_NEGATION_BEFORE_RE = re.compile(
    r"(?:\bнет\b|\bбез\b|\bне\s+имею\b|\bне\s+было\b|\bне\s+заявляю\b|\bотсутству\w*\b|\bпока\s+нет\b|\bне\s+претендую\b)",
    re.IGNORECASE,
)
_NEGATION_AFTER_RE = re.compile(
    r"^[^.!?\n,;]{0,35}?(?:\bнет\b|\bпока\s+нет\b|\bотсутству\w*\b|\bне\s+имею\b)",
    re.IGNORECASE,
)

_FORBIDDEN_JARGON_AND_TYPO_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Запрещённый жаргон «SQLite WAL»", re.compile(r"\bsqlite\s+wal\b|\bwal[\s-]?режим\w*", re.IGNORECASE)),
    ("Выдуманный кейс про «оконные функции» SQL", re.compile(r"\bоконн(?:ыми|ых|ые|ая|ую)\s+функци(?:ями|й|и|ях|я|ю)\b", re.IGNORECASE)),
    ("Запрещённый жаргон «Playwright E2E»", re.compile(r"\bplaywright\s+e2e\b|\b\d+\s+playwright\b", re.IGNORECASE)),
    ("Запрещённый жаргон «Vitest»", re.compile(r"\bvitest\b", re.IGNORECASE)),
    ("Запрещённый жаргон «SSE-стриминг»", re.compile(r"\bsse[\s-]?стриминг\w*", re.IGNORECASE)),
    ("Запрещённый жаргон «66-модульный»", re.compile(r"\b66[\s-]?модульн\w*", re.IGNORECASE)),
    ("Запрещённый жаргон «HTMX»", re.compile(r"\bhtmx\b", re.IGNORECASE)),
    ("Искажённое название «Antigraded» вместо «Antigravity»", re.compile(r"\bantigraded\b", re.IGNORECASE)),
    ("Устаревший жаргон «React 19»", re.compile(r"\breact\s*19\b", re.IGNORECASE)),
    ("Опечатка «со стеклом» вместо «со стеком»", re.compile(r"\b(?:со|с)\s+стеклом\b|\bстеклом\s+(?:веб|технологи|инструмент)", re.IGNORECASE)),
    ("Инородные иероглифы в русском письме", re.compile(r"[\u4e00-\u9fff]")),
)

# Подозрительные выдуманные байки, которых нет в real_cases / projects_bank
_SUSPICIOUS_FABRICATION_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "Подозрение на выдуманный кейс про Raspberry Pi",
        re.compile(r"\braspberry\s*pi\b", re.IGNORECASE),
        "raspberry",
    ),
    (
        "Подозрение на выдуманную историю про ночной скрипт FFmpeg",
        re.compile(r"\bночн(?:ой|ые|ых|ым)\s+скрипт\w*[^.\n]{0,40}ffmpeg|ffmpeg[^.\n]{0,40}ночн(?:ой|ые|ых|ым)", re.IGNORECASE),
        "ночной скрипт",
    ),
)


def _normalize_letter_basic(raw: Any) -> str:
    if raw is None:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    lines = [re.sub(r"[ \t]+$", "", ln) for ln in text.split("\n")]
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def vacancy_requires_human_answer(description: str) -> str | None:
    """Возвращает найденный фрагмент требования написать ответ от руки «без ИИ», либо None."""
    text = (description or "").strip()
    if not text:
        return None
    for pat in _HUMAN_ONLY_PATTERNS:
        m = pat.search(text)
        if m:
            snippet = re.sub(r"\s+", " ", m.group(0)).strip(" .,:;\"'«»")
            return snippet[:160]
    return None


def sanitize_ai_style_markers(text: str) -> str:
    """Детерминированный Anti-AI-Marker санитайзер живого стиля: убирает длинные/средние тире (—/–) и опечатки LLM."""
    if not text:
        return ""
    cleaned = _normalize_letter_basic(text)
    if not cleaned:
        return ""

    # 1. Заменяем длинные и средние тире (— / – / ― / −) на естественную пунктуацию, не ломая пробелы
    out_lines: list[str] = []
    for ln in cleaned.splitlines():
        # Маркер списка в начале строки: "— Проект" -> "- Проект"
        ln = re.sub(r"^(\s*)[—–―−]\s+", r"\1- ", ln)
        # Числовые диапазоны и интервалы: "2–3", "2023—2026", "90–120к" -> "2-3", "2023-2026", "90-120к"
        ln = re.sub(r"(\d)\s*[—–―−]\s*(\d)", r"\1-\2", ln)
        # Тире с пробелами или без внутри текста -> аккуратный короткий дефис " - "
        ln = re.sub(r"\s*[—–―−]\s*", " - ", ln)
        ln = re.sub(r"[ \t]{2,}", " ", ln).rstrip()
        out_lines.append(ln)
    cleaned = "\n".join(out_lines)

    # 2. Исправляем частые опечатки LLM (доводжу -> довожу, Antigraded -> Antigravity и др.)
    for pat, repl in _COMMON_LLM_TYPOS:
        cleaned = pat.sub(repl, cleaned)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def vacancy_asks_for_email(description: str, apply_checklist: list[str] | None = None) -> bool:
    """Возвращает True, если вакансия или чек-лист отклика явно просит указать email в отклике."""
    if apply_checklist:
        cl_blob = " ".join(str(x or "") for x in apply_checklist).lower()
        if any(tok in cl_blob for tok in ("почт", "email", "e-mail")):
            return True
    if description and _EMAIL_REQUEST_RE.search(description):
        return True
    return False


def vacancy_asks_for_salary(description: str, apply_checklist: list[str] | None = None) -> bool:
    """Возвращает True, если вакансия или чек-лист явно просит указать зарплатные ожидания."""
    if apply_checklist:
        cl_blob = " ".join(str(x or "") for x in apply_checklist).lower()
        if any(tok in cl_blob for tok in ("зп", "з/п", "зарплат", "ожидания по доход", "salary", "вилку")):
            return True
    if description and _SALARY_REQUEST_RE.search(description):
        return True
    return False


def vacancy_asks_for_phone(description: str, apply_checklist: list[str] | None = None) -> bool:
    """Возвращает True, если вакансия или чек-лист явно просит указать телефон или WhatsApp."""
    if apply_checklist:
        cl_blob = " ".join(str(x or "") for x in apply_checklist).lower()
        if any(tok in cl_blob for tok in ("телефон", "whatsapp", "ватсап", "вотсап", "номер для связи", "phone")):
            return True
    if description and _PHONE_REQUEST_RE.search(description):
        return True
    return False


def _canonicalize_url(raw_url: str) -> str:
    u = str(raw_url or "").strip().rstrip(".,);:!?»\"'")
    if not u:
        return ""
    if not re.match(r"^https?://", u, re.IGNORECASE):
        u = "https://" + u.lstrip("/")
    u = re.sub(r"^https?://(?:www\.)?", "https://", u, flags=re.IGNORECASE)
    return u.rstrip("/").lower()


def extract_allowed_profile_urls(
    profile: ProfileConfig | None,
    vacancy_description: str = "",
) -> set[str]:
    """Собирает белый список разрешённых URL строго из полей профиля кандидата и текста самой вакансии."""
    allowed: set[str] = set()
    sources: list[str] = []
    if profile is not None:
        sources.extend(
            [
                profile.portfolio_url or "",
                profile.projects_bank or "",
                profile.bio or "",
                profile.real_cases or "",
                "\n".join(profile.facts.projects_brief or []),
            ]
        )
        tg = (profile.telegram_contact or "").strip()
        if tg:
            handle = tg.lstrip("@").strip()
            if handle and not handle.startswith("http"):
                allowed.add(_canonicalize_url(f"https://t.me/{handle}"))
            elif handle.startswith("http"):
                sources.append(handle)
    if vacancy_description:
        sources.append(vacancy_description)

    for blob in sources:
        for m in _URL_IN_LETTER_RE.finditer(blob):
            canon = _canonicalize_url(m.group(0))
            if canon:
                allowed.add(canon)
    return allowed


def detect_unauthorized_urls(
    letter: str,
    *,
    profile: ProfileConfig | None = None,
    vacancy_description: str = "",
) -> list[str]:
    """Находит URL в письме (вкл. выдуманные ссылки на отдельные репозитории), которых нет в профиле кандидата."""
    if not letter or profile is None:
        return []
    allowed = extract_allowed_profile_urls(profile, vacancy_description)
    bad: list[str] = []
    seen: set[str] = set()
    for m in _URL_IN_LETTER_RE.finditer(letter):
        raw = m.group(0).strip().rstrip(".,);:!?»\"'")
        canon = _canonicalize_url(raw)
        if not canon or canon in seen:
            continue
        if canon in allowed:
            continue
        # Не считаем разрешённым выдуманный репозиторий github.com/user/fake-repo при общем профиле github.com/user
        seen.add(canon)
        bad.append(raw)
    return bad


def _compile_banned_project_pattern(project_name: str) -> re.Pattern[str] | None:
    clean = str(project_name or "").strip()
    if not clean:
        return None
    tokens = [re.escape(tok) for tok in re.split(r"[\s_-]+", clean) if tok]
    if not tokens:
        return None
    expr = r"[\s_-]+".join(tokens)
    return re.compile(rf"(?<![A-Za-zА-Яа-яЁё0-9]){expr}(?![A-Za-zА-Яа-яЁё0-9])", re.IGNORECASE)


def detect_excluded_projects(letter: str, profile: ProfileConfig | None) -> list[str]:
    """Возвращает список запрещённых проектов из excluded_projects_for_letters, найденных в письме."""
    if not letter or profile is None:
        return []
    banned_list = [str(x).strip() for x in (profile.excluded_projects_for_letters or []) if str(x).strip()]
    if not banned_list:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for name in banned_list:
        pat = _compile_banned_project_pattern(name)
        if pat is None:
            continue
        if pat.search(letter):
            low = name.lower()
            if low not in seen:
                seen.add(low)
                found.append(name)
    return found


def detect_letter_placeholders(letter: str) -> list[str]:
    """Возвращает список незаполненных заглушек вида [НАПИСАТЬ...], [УКАЗАТЬ_EMAIL] в тексте письма."""
    if not letter:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for m in _PLACEHOLDER_RE.finditer(letter):
        tok = m.group(0).strip()
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            out.append(tok[:120])
    return out


def _profile_english_is_non_fluent(profile: ProfileConfig | None) -> bool:
    if profile is None or not profile.languages:
        return False
    en_val = ""
    for k, v in profile.languages.items():
        if str(k).strip().lower() in ("en", "eng", "english", "английский"):
            en_val = str(v or "").strip().lower()
            break
    if not en_val:
        return False
    if any(tok in en_val for tok in ("c1", "c2", "native", "родной", "свободно владею", "fluent")):
        if "не свободн" not in en_val and "не c1" not in en_val and "не fluent" not in en_val:
            return False
    return any(
        tok in en_val
        for tok in ("переводчик", "словар", "базов", "a1", "a2", "b1", "не свободн", "не c1", "не fluent", "с ии")
    )


def detect_language_overclaims(letter: str, profile: ProfileConfig | None) -> list[str]:
    """Проверяет, не приписывает ли письмо свободное владение языком сверх profile.languages."""
    if not letter or not _profile_english_is_non_fluent(profile):
        return []
    m = _FLUENT_EN_CLAIM_RE.search(letter)
    if m:
        return [f"Завышен уровень английского сверх profile.languages (найдено: «{m.group(0)}»)"]
    return []


def _extract_vacancy_emails(vacancy_description: str) -> set[str]:
    if not vacancy_description:
        return set()
    return {
        m.group(0).strip().lower()
        for m in _ANY_EMAIL_RE.finditer(vacancy_description)
        if m.group(0).isascii()
    }


def detect_invalid_emails(
    letter: str,
    *,
    profile: ProfileConfig | None = None,
    vacancy_description: str = "",
) -> list[tuple[str, str]]:
    """Находит в письме битые/не-ASCII или чужие/выдуманные email. Возвращает пары (найденный_email, причина)."""
    if not letter:
        return []
    prof_email = (profile.email.strip() if profile is not None else "")
    prof_email_low = prof_email.lower()
    vac_emails = _extract_vacancy_emails(vacancy_description)

    bad: list[tuple[str, str]] = []
    seen: set[str] = set()
    for m in _ANY_EMAIL_RE.finditer(letter):
        addr = m.group(0).strip()
        low = addr.lower()
        if low in seen:
            continue
        seen.add(low)
        if not addr.isascii() or not _ASCII_EMAIL_FULL_RE.match(addr):
            bad.append((addr, "содержит кириллические или недопустимые символы"))
            continue
        if low in vac_emails:
            continue
        if not prof_email_low:
            bad.append((addr, "выдуманный email (в профиле email не указан)"))
        elif low != prof_email_low:
            bad.append((addr, f"не совпадает с email профиля ({prof_email})"))
    return bad


def _is_negated_commercial_claim(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 45) : start]
    after = text[end : min(len(text), end + 50)]
    if _NEGATION_BEFORE_RE.search(before):
        return True
    if _NEGATION_AFTER_RE.search(after):
        return True
    return False


def _preserve_first_cap(src: str, repl: str) -> str:
    if src and repl and src[0].isupper():
        return repl[0].upper() + repl[1:]
    return repl


# Пары глаголов/кратких форм 1-го лица (мужской род <-> женский род)
_FIRST_PERSON_GENDER_PAIRS: tuple[tuple[str, str], ...] = (
    ("готов", "готова"),
    ("рад", "рада"),
    ("сам", "сама"),
    ("работал", "работала"),
    ("занимался", "занималась"),
    ("вёл", "вела"),
    ("вел", "вела"),
    ("разрабатывал", "разрабатывала"),
    ("разработал", "разработала"),
    ("запускал", "запускала"),
    ("запустил", "запустила"),
    ("настроил", "настроила"),
    ("настраивал", "настраивала"),
    ("собрал", "собрала"),
    ("собирал", "собирала"),
    ("смог", "смогла"),
    ("изучил", "изучила"),
    ("изучал", "изучала"),
    ("выстроил", "выстроила"),
    ("выстраивал", "выстраивала"),
    ("внедрил", "внедрила"),
    ("внедрял", "внедряла"),
    ("автоматизировал", "автоматизировала"),
    ("проверял", "проверяла"),
    ("проверил", "проверила"),
    ("отвечал", "отвечала"),
    ("участвовал", "участвовала"),
    ("руководил", "руководила"),
    ("организовал", "организовала"),
    ("подготовил", "подготовила"),
    ("провёл", "провела"),
    ("провел", "провела"),
    ("писал", "писала"),
    ("написал", "написала"),
    ("делал", "делала"),
    ("сделал", "сделала"),
    ("решал", "решала"),
    ("решил", "решила"),
    ("помогал", "помогала"),
    ("поддерживал", "поддерживала"),
    ("сопровождал", "сопровождала"),
    ("тестировал", "тестировала"),
    ("анализировал", "анализировала"),
    ("заметил", "заметила"),
    ("обнаружил", "обнаружила"),
    ("исправил", "исправила"),
    ("довёл", "довела"),
    ("довел", "довела"),
    ("доводил", "доводила"),
    ("разбирался", "разбиралась"),
    ("сталкивался", "сталкивалась"),
    ("подключался", "подключалась"),
    ("учился", "училась"),
    ("научился", "научилась"),
    ("добился", "добилась"),
    ("закрывал", "закрывала"),
    ("закрыл", "закрыла"),
    ("выполнял", "выполняла"),
    ("выполнил", "выполнила"),
    ("оптимизировал", "оптимизировала"),
    ("перевёл", "перевела"),
    ("перевел", "перевела"),
    ("сократил", "сократила"),
    ("увеличил", "увеличила"),
    ("ускорил", "ускорила"),
)

_MALE_TO_FEMALE_MAP: dict[str, str] = {m: f for m, f in _FIRST_PERSON_GENDER_PAIRS}
_FEMALE_TO_MALE_MAP: dict[str, str] = {
    f: ("вёл" if f == "вела" else "провёл" if f == "провела" else "довёл" if f == "довела" else "перевёл" if f == "перевела" else m)
    for m, f in _FIRST_PERSON_GENDER_PAIRS
}

_MALE_VERBS_ALT = "|".join(sorted((re.escape(k) for k in _MALE_TO_FEMALE_MAP), key=len, reverse=True))
_FEMALE_VERBS_ALT = "|".join(sorted((re.escape(k) for k in _FEMALE_TO_MALE_MAP), key=len, reverse=True))

_ADV_BRIDGE = (
    r"(?:\s+(?:уже|также|лично|ранее|недавно|быстро|сразу|честно|активно|успешно|"
    r"самостоятельно|регулярно|параллельно|дополнительно|тоже|не|бы|сам|сама)){0,2}"
)

# 1-е лицо с местоимением «я»: «я готов», «я уже работал», «я лично занималась», «я смог»
_YA_MALE_RE = re.compile(
    rf"(?P<prefix>\bя{_ADV_BRIDGE}\s+)(?P<word>{_MALE_VERBS_ALT})(?![а-яё])",
    re.IGNORECASE,
)
_YA_FEMALE_RE = re.compile(
    rf"(?P<prefix>\bя{_ADV_BRIDGE}\s+)(?P<word>{_FEMALE_VERBS_ALT})(?![а-яё])",
    re.IGNORECASE,
)

# Безусловные конструкции автора письма без «я»: «буду рад(а)», «рад(а) буду», «готов(а) обсудить/подключиться/...»
_BUDU_RAD_MALE_RE = re.compile(r"\b(?P<p1>буду\s+)(?P<word>рад)(?![а-яё])", re.IGNORECASE)
_RAD_BUDU_MALE_RE = re.compile(r"\b(?P<word>рад)(?P<p2>\s+буду)\b", re.IGNORECASE)
_BUDU_RADA_FEMALE_RE = re.compile(r"\b(?P<p1>буду\s+)(?P<word>рада)(?![а-яё])", re.IGNORECASE)
_RADA_BUDU_FEMALE_RE = re.compile(r"\b(?P<word>рада)(?P<p2>\s+буду)\b", re.IGNORECASE)

_GOTOV_ACTION_MALE_RE = re.compile(
    r"(?P<lead>^|[.!?\n]\s*|,\s*)(?P<word>готов)(?P<tail>\s+(?:обсудить|подключиться|выполнить|показать|рассказать|ответить|выйти|приступить|погрузиться|пройти|пообщаться|созвониться|взяться)\b)",
    re.IGNORECASE | re.MULTILINE,
)
_GOTOVA_ACTION_FEMALE_RE = re.compile(
    r"(?P<lead>^|[.!?\n]\s*|,\s*)(?P<word>готова)(?P<tail>\s+(?:обсудить|подключиться|выполнить|показать|рассказать|ответить|выйти|приступить|погрузиться|пройти|пообщаться|созвониться|взяться)\b)",
    re.IGNORECASE | re.MULTILINE,
)

# Зачины предложений автора без существительного-подлежащего 3-го лица: «Ранее работал...», «Из похожего уже собирал...»
_AUTHOR_LEAD_MALE_RE = re.compile(
    rf"(?P<lead>(?:^|[.!?\n]\s*)(?:ранее|лично|самостоятельно|из\s+похожего(?:\s+уже)?|на\s+практике(?:\s+уже)?|на\s+прошлом\s+месте|в\s+прошлых\s+проектах){_ADV_BRIDGE}\s+)(?P<word>{_MALE_VERBS_ALT})(?![а-яё])",
    re.IGNORECASE | re.MULTILINE,
)
_AUTHOR_LEAD_FEMALE_RE = re.compile(
    rf"(?P<lead>(?:^|[.!?\n]\s*)(?:ранее|лично|самостоятельно|из\s+похожего(?:\s+уже)?|на\s+практике(?:\s+уже)?|на\s+прошлом\s+месте|в\s+прошлых\s+проектах){_ADV_BRIDGE}\s+)(?P<word>{_FEMALE_VERBS_ALT})(?![а-яё])",
    re.IGNORECASE | re.MULTILINE,
)

# Родовые маркеры для нейтрального режима (`gender_mode == "neutral"`)
_NEUTRAL_VIOLATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bя\s+(?:уже\s+|также\s+)?готов(?:а)?\b", re.IGNORECASE),
    re.compile(r"(?:^|[.!?\n]\s*|,\s*)готов(?:а)?\s+(?:подключиться|обсудить|выполнить|показать|рассказать|ответить|выйти|приступить)\b", re.IGNORECASE | re.MULTILINE),
    re.compile(r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)\b", re.IGNORECASE),
    re.compile(rf"\bя{_ADV_BRIDGE}\s+(?:{_MALE_VERBS_ALT}|{_FEMALE_VERBS_ALT})(?![а-яё])", re.IGNORECASE),
)


def _resolve_profile_gender_and_lang(profile: ProfileConfig | None) -> tuple[str, str]:
    if profile is None:
        return "auto", "ru"
    gm = str(getattr(profile, "gender_mode", "auto") or "auto").strip().lower()
    if gm not in ("female", "male", "neutral", "auto"):
        gm = "auto"
    tl = str(getattr(profile, "target_language", "") or getattr(profile, "language", "ru") or "ru").strip().lower()
    lang = "en" if tl == "en" else "ru"
    return gm, lang


def detect_gender_mode_violations(letter: str, profile: ProfileConfig | None) -> list[str]:
    """Проверяет черновик письма на нарушение выбранного грамматического рода (`female` / `male` / `neutral`)."""
    if not letter or profile is None:
        return []
    gm, lang = _resolve_profile_gender_and_lang(profile)
    if lang == "en" or gm == "auto":
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _collect(snippet: str) -> None:
        clean_s = re.sub(r"\s+", " ", snippet).strip(" ,.;:!?")
        low = clean_s.lower()
        if clean_s and low not in seen:
            seen.add(low)
            found.append(clean_s)

    if gm == "female":
        for pat in (_YA_MALE_RE, _BUDU_RAD_MALE_RE, _RAD_BUDU_MALE_RE, _GOTOV_ACTION_MALE_RE, _AUTHOR_LEAD_MALE_RE):
            for m in pat.finditer(letter):
                _collect(m.group(0))
        if found:
            return [
                f"Нарушение женского грамматического рода (gender_mode='female'): найдены мужские формы 1-го лица ({', '.join(f'«{x}»' for x in found[:4])}) - перепиши строго в женском роде («работала», «готова», «буду рада»)"
            ]

    elif gm == "male":
        for pat in (_YA_FEMALE_RE, _BUDU_RADA_FEMALE_RE, _RADA_BUDU_FEMALE_RE, _GOTOVA_ACTION_FEMALE_RE, _AUTHOR_LEAD_FEMALE_RE):
            for m in pat.finditer(letter):
                _collect(m.group(0))
        if found:
            return [
                f"Нарушение мужского грамматического рода (gender_mode='male'): найдены женские формы 1-го лица ({', '.join(f'«{x}»' for x in found[:4])}) - перепиши строго в мужском роде («работал», «готов», «буду рад»)"
            ]

    elif gm == "neutral":
        for pat in _NEUTRAL_VIOLATION_PATTERNS:
            for m in pat.finditer(letter):
                _collect(m.group(0))
        if found:
            return [
                f"Нарушение нейтральной подачи (gender_mode='neutral'): найдены родовые формы 1-го лица ({', '.join(f'«{x}»' for x in found[:4])}) - используй безличные конструкции («могу подключиться», «с интересом обсужу», «есть опыт работы»)"
            ]

    return []


def fix_gender_mode_in_letter(letter: str, profile: ProfileConfig | None) -> tuple[str, list[str]]:
    """Детерминированно исправляет родовые маркеры 1-го лица в письме согласно `profile.gender_mode`."""
    if not letter or profile is None:
        return letter, []
    gm, lang = _resolve_profile_gender_and_lang(profile)
    if lang == "en" or gm == "auto":
        return letter, []

    text = letter
    changes_count = 0

    if gm == "female":
        def _to_fem_word(w: str) -> str:
            mapped = _MALE_TO_FEMALE_MAP.get(w.lower(), w)
            return _preserve_first_cap(w, mapped)

        def _sub_ya_m(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            pref = re.sub(r"\bсам\b", lambda sm: _preserve_first_cap(sm.group(0), "сама"), m.group("prefix"), flags=re.IGNORECASE)
            return f"{pref}{_to_fem_word(m.group('word'))}"

        def _sub_budu_rad(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('p1')}{_to_fem_word(m.group('word'))}"

        def _sub_rad_budu(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{_to_fem_word(m.group('word'))}{m.group('p2')}"

        def _sub_gotov_act(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('lead')}{_to_fem_word(m.group('word'))}{m.group('tail')}"

        def _sub_lead_m(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('lead')}{_to_fem_word(m.group('word'))}"

        text = _YA_MALE_RE.sub(_sub_ya_m, text)
        text = _BUDU_RAD_MALE_RE.sub(_sub_budu_rad, text)
        text = _RAD_BUDU_MALE_RE.sub(_sub_rad_budu, text)
        text = _GOTOV_ACTION_MALE_RE.sub(_sub_gotov_act, text)
        text = _AUTHOR_LEAD_MALE_RE.sub(_sub_lead_m, text)
        if changes_count:
            return text, ["Автоматически исправлен грамматический род 1-го лица на женский"]

    elif gm == "male":
        def _to_male_word(w: str) -> str:
            mapped = _FEMALE_TO_MALE_MAP.get(w.lower(), w)
            return _preserve_first_cap(w, mapped)

        def _sub_ya_f(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            pref = re.sub(r"\bсама\b", lambda sm: _preserve_first_cap(sm.group(0), "сам"), m.group("prefix"), flags=re.IGNORECASE)
            return f"{pref}{_to_male_word(m.group('word'))}"

        def _sub_budu_rada(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('p1')}{_to_male_word(m.group('word'))}"

        def _sub_rada_budu(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{_to_male_word(m.group('word'))}{m.group('p2')}"

        def _sub_gotova_act(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('lead')}{_to_male_word(m.group('word'))}{m.group('tail')}"

        def _sub_lead_f(m: re.Match[str]) -> str:
            nonlocal changes_count
            changes_count += 1
            return f"{m.group('lead')}{_to_male_word(m.group('word'))}"

        text = _YA_FEMALE_RE.sub(_sub_ya_f, text)
        text = _BUDU_RADA_FEMALE_RE.sub(_sub_budu_rada, text)
        text = _RADA_BUDU_FEMALE_RE.sub(_sub_rada_budu, text)
        text = _GOTOVA_ACTION_FEMALE_RE.sub(_sub_gotova_act, text)
        text = _AUTHOR_LEAD_FEMALE_RE.sub(_sub_lead_f, text)
        if changes_count:
            return text, ["Автоматически исправлен грамматический род 1-го лица на мужской"]

    elif gm == "neutral":
        def _mark(m: re.Match[str], repl: str) -> str:
            nonlocal changes_count
            changes_count += 1
            return _preserve_first_cap(m.group(0).lstrip(), repl)

        # «я готов(а) подключиться» -> «могу подключиться», «я готов(а) <инфинитив>» -> «могу <инфинитив>», иначе «могу подключиться»
        text = re.sub(
            r"\bя\s+(?:уже\s+|также\s+)?готов(?:а)?\s+подключиться\b",
            lambda m: _mark(m, "могу подключиться"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bя\s+(?:уже\s+|также\s+)?готов(?:а)?(?=\s+[а-яё]+(?:ть|ться|ти)\b)",
            lambda m: _mark(m, "могу"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bя\s+(?:уже\s+|также\s+)?готов(?:а)?\b",
            lambda m: _mark(m, "могу подключиться"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"(?P<lead>^|[.!?\n]\s*|,\s*)(?P<tok>готов(?:а)?)(?P<tail>\s+(?:подключиться|обсудить|выполнить|показать|рассказать|ответить|выйти|приступить)\b)",
            lambda m: (
                f"{m.group('lead')}{_mark(m, 'могу') if False else ''}"
            ) or f"{m.group('lead')}{_preserve_first_cap(m.group('tok'), 'могу')}{m.group('tail')}",
            text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        # Посчитаем срабатывания начального «Готов(а) <инфинитив>» корректно:
        if text != letter:
            changes_count = max(changes_count, 1)

        # «буду рад(а) обсудить» -> «с интересом обсужу», «буду рад(а) пообщаться» -> «с интересом пообщаюсь», прочие -> «с интересом обсужу»
        text = re.sub(
            r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)\s+(?:обсудить|поговорить)\b",
            lambda m: _mark(m, "с интересом обсужу"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)\s+пообщаться\b",
            lambda m: _mark(m, "с интересом пообщаюсь"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)\s+ответить\b",
            lambda m: _mark(m, "с интересом отвечу"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)(?=\s+[а-яё]+(?:ть|ться|ти)\b)",
            lambda m: _mark(m, "могу"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\b(?:буду\s+рад(?:а)?|рад(?:а)?\s+буду)\b",
            lambda m: _mark(m, "с интересом обсужу"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bя\s+(?:ранее\s+|уже\s+)?работал(?:а)?\s+с\b",
            lambda m: _mark(m, "есть опыт работы с"),
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"\bя\s+(?:ранее\s+|уже\s+)?занимал(?:ся|ась)\b",
            lambda m: _mark(m, "есть практический опыт в"),
            text,
            flags=re.IGNORECASE,
        )
        if changes_count or text != letter:
            return text, ["Автоматически заменены родовые формы на нейтральные конструкции"]

    return text, []


def detect_cover_letter_violations(
    letter: str,
    *,
    vacancy_description: str = "",
    profile: ProfileConfig | None = None,
    apply_checklist: list[str] | None = None,
) -> list[str]:
    """Детерминированно проверяет черновик письма на пафос, запрещённые роли, проекты из бан-листа, email, язык, жаргон и правило «без ИИ»."""
    text = _normalize_letter_basic(letter)
    if not text:
        return []

    violations: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            violations.append(msg)

    for label, pat in _FORBIDDEN_ROLE_AND_HYPE_RULES:
        m = pat.search(text)
        if m:
            _add(f"{label} (найдено: «{m.group(0)}»)")

    for m in _COMMERCIAL_DEV_CLAIM_RE.finditer(text):
        if not _is_negated_commercial_claim(text, m.start(), m.end()):
            _add(f"Ложное заявление «коммерческий опыт разработки» (найдено: «{m.group(0)}»)")
            break

    for label, pat in _FORBIDDEN_JARGON_AND_TYPO_RULES:
        m = pat.search(text)
        if m:
            _add(f"{label} (найдено: «{m.group(0)}»)")

    for label, pat in _UNREALISTIC_PROMISE_RULES:
        m = pat.search(text)
        if m:
            _add(f"{label} (найдено: «{m.group(0)}»)")

    if "доводжу" in text.lower():
        _add("Опечатка «доводжу» вместо «довожу»")

    # Проверка запрещённых выдуманных URL на проекты/репозитории, которых нет в профиле
    for bad_url in detect_unauthorized_urls(text, profile=profile, vacancy_description=vacancy_description):
        _add(f"Выдуманная или отсутствующая в профиле ссылка «{bad_url}» — используй только точные URL из профиля/портфолио")

    # Проверка непрошеной зарплаты в письме (когда работодатель её не запрашивал)
    if not vacancy_asks_for_salary(vacancy_description, apply_checklist):
        prof_sal = (profile.salary_expectation.strip() if profile is not None else "")
        has_sal_mention = bool(_UNSOLICITED_SALARY_LINE_RE.search(text) or _UNSOLICITED_SALARY_INLINE_RE.search(text))
        if prof_sal and len(prof_sal) >= 6 and prof_sal.lower() in text.lower():
            has_sal_mention = True
        if has_sal_mention:
            _add("В письме указаны зарплатные ожидания, хотя работодатель не просил указывать ЗП в отклике")

    # Проверка непрошеного телефона / WhatsApp в контактах письма
    if not vacancy_asks_for_phone(vacancy_description, apply_checklist):
        prof_wa = (profile.whatsapp_contact.strip() if profile is not None else "")
        has_phone = bool(_WHATSAPP_LINE_RE.search(text) or _PHONE_NUMBER_RE.search(text))
        if prof_wa and len(prof_wa) >= 7 and prof_wa in text:
            has_phone = True
        if has_phone:
            _add("В письме указан номер телефона/WhatsApp, хотя работодатель не просил телефон (оставь только Email, Telegram и портфолио)")

    # Проверка выдуманных историй, отсутствующих в real_cases / projects_bank профиля
    allowed_source_blob = ""
    if profile is not None:
        allowed_source_blob = f"{profile.real_cases or ''}\n{profile.projects_bank or ''}".lower()
    for label, pat, keyword in _SUSPICIOUS_FABRICATION_RULES:
        if keyword not in allowed_source_blob:
            m = pat.search(text)
            if m:
                _add(f"{label} (найдено: «{m.group(0)}»)")

    # Проверка упоминаний запрещённых проектов из excluded_projects_for_letters
    for banned_proj in detect_excluded_projects(text, profile):
        _add(
            f"Упомянут запрещённый проект из excluded_projects_for_letters: «{banned_proj}» — "
            "ПОЛНОСТЬЮ УДАЛИ упоминание и замени на разрешённый проект из projects_bank"
        )

    # Проверка email-адресов (кириллица/не-ASCII и несовпадение с profile.email)
    for bad_addr, reason in detect_invalid_emails(text, profile=profile, vacancy_description=vacancy_description):
        _add(f"Некорректный email в письме «{bad_addr}»: {reason}")

    # Проверка завышения уровня языка сверх profile.languages
    for lang_viol in detect_language_overclaims(text, profile):
        _add(lang_viol)

    # Проверка соблюдения выбранного грамматического рода (gender_mode: female / male / neutral)
    for gender_viol in detect_gender_mode_violations(text, profile):
        _add(gender_viol)

    # Проверка обязательного email, если вакансия просит указать почту
    if profile is not None and vacancy_asks_for_email(vacancy_description, apply_checklist):
        prof_email = profile.email.strip()
        if prof_email and prof_email.lower() not in text.lower():
            _add(f"Вакансия просит указать email в отклике, но реальный email профиля ({prof_email}) отсутствует в письме")
        elif not prof_email and "[указать_email]" not in text.lower():
            _add("Вакансия просит указать email, а в профиле email пуст — нужно вставить строго заглушку [УКАЗАТЬ_EMAIL]")

    # Проверка правила «без ИИ» -> обязательна заглушка [НАПИСАТЬ ОТ РУКИ: ...]
    human_req = vacancy_requires_human_answer(vacancy_description)
    if human_req and not _MANUAL_PLACEHOLDER_RE.search(text):
        _add(
            f"Нарушение правила «без ИИ»: в вакансии есть «{human_req}», но в письме отсутствует заглушка [НАПИСАТЬ ОТ РУКИ: ...]"
        )

    return violations


def _strip_banned_project_mentions(text: str, banned_projects: list[str]) -> tuple[str, list[str]]:
    """Аккуратно удаляет оставшиеся упоминания запрещённых проектов из текста письма (страховочный фолбэк)."""
    cleaned = text
    removed: list[str] = []
    for name in banned_projects:
        pat = _compile_banned_project_pattern(name)
        if pat is None or not pat.search(cleaned):
            continue
        removed.append(name)
        # 1. Если запрещённый проект — отдельный пункт списка («— Universal AI Job Radar...»), удаляем строку целиком
        new_lines: list[str] = []
        for ln in cleaned.splitlines():
            if re.match(r"^\s*(?:[-—–•*]|\d+[.)])\s*", ln) and pat.search(ln):
                continue
            new_lines.append(ln)
        cleaned = "\n".join(new_lines)
        # 2. Если остался внутри абзаца (например «Проект А и Запрещённый Проект»), вычищаем связку и токен
        if pat.search(cleaned):
            cleaned = re.sub(
                rf"(?:,\s*|\s+и\s+|\s*[,/]\s*){pat.pattern}",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            cleaned = re.sub(
                rf"{pat.pattern}(?:\s+и\s+|\s*,\s*)",
                "",
                cleaned,
                flags=re.IGNORECASE,
            )
            cleaned = pat.sub("", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, removed


def validate_and_fix_cover_letter(
    letter: str,
    *,
    profile: ProfileConfig | None = None,
    vacancy_description: str = "",
    apply_checklist: list[str] | None = None,
    strip_banned: bool = True,
) -> tuple[str, list[str]]:
    """Детерминированный Python-пост-валидатор готового письма.

    1. Проверяет все email-адреса: запрет не-ASCII/кириллицы; любой адрес != profile.email заменяется на profile.email
       (или на [УКАЗАТЬ_EMAIL], если email в профиле пуст) + выставляет предупреждение.
    2. Проверяет наличие запрещённых проектов (excluded_projects_for_letters): при strip_banned=True вычищает
       оставшиеся утечки и выставляет предупреждение.
    3. Собирает letter_warnings (заглушки [...], [УКАЗАТЬ_EMAIL], исправления email, утечки, завышение языка).
    """
    text = sanitize_ai_style_markers(letter)
    if not text:
        return "", []

    warnings: list[str] = []
    seen_w: set[str] = set()

    def _warn(msg: str) -> None:
        key = msg.strip().lower()
        if key and key not in seen_w:
            seen_w.add(key)
            warnings.append(msg.strip()[:300])

    prof_email = profile.email.strip() if profile is not None else ""
    valid_prof_email = prof_email if (prof_email and prof_email.isascii() and _ASCII_EMAIL_FULL_RE.match(prof_email)) else ""
    vac_emails = _extract_vacancy_emails(vacancy_description)

    # 1. Проверка и автозамена всех некорректных / не-ASCII / чужих email-адресов
    def _replace_email(match: re.Match[str]) -> str:
        found = match.group(0).strip()
        low = found.lower()
        is_valid_ascii = found.isascii() and bool(_ASCII_EMAIL_FULL_RE.match(found))
        if is_valid_ascii and low in vac_emails:
            return found
        if is_valid_ascii and valid_prof_email and low == valid_prof_email.lower():
            return found
        replacement = valid_prof_email or "[УКАЗАТЬ_EMAIL]"
        if not is_valid_ascii:
            _warn(f"Исправлен некорректный (не-ASCII/кириллический) email «{found}» -> «{replacement}»")
        elif not valid_prof_email:
            _warn(f"Удалён выдуманный email «{found}» (в профиле email не задан - вставлена заглушка [УКАЗАТЬ_EMAIL])")
        else:
            _warn(f"Заменён неверный email «{found}» -> «{replacement}»")
        return replacement

    text = _ANY_EMAIL_RE.sub(_replace_email, text)

    # Если вакансия просит указать email, а в тексте нет ни реального email профиля, ни [УКАЗАТЬ_EMAIL]
    if vacancy_asks_for_email(vacancy_description, apply_checklist):
        has_prof_email = bool(valid_prof_email and valid_prof_email.lower() in text.lower())
        has_email_placeholder = "[указать_email]" in text.lower()
        if not has_prof_email and not has_email_placeholder:
            if valid_prof_email:
                text = f"{text}\n\nEmail для связи: {valid_prof_email}"
            else:
                text = f"{text}\n\nEmail для связи: [УКАЗАТЬ_EMAIL]"
                _warn("Вакансия просит указать email, но в профиле он не заполнен - добавлена заглушка [УКАЗАТЬ_EMAIL]")

    # 1.1. Удаление непрошеного телефона / WhatsApp (если работодатель его не просил)
    if not vacancy_asks_for_phone(vacancy_description, apply_checklist):
        had_phone = False
        new_t = _WHATSAPP_LINE_RE.sub("", text)
        if new_t != text:
            had_phone = True
            text = new_t
        new_t = _WHATSAPP_INLINE_RE.sub("", text)
        if new_t != text:
            had_phone = True
            text = new_t
        if profile is not None and profile.whatsapp_contact.strip() and len(profile.whatsapp_contact.strip()) >= 7:
            wa_val = profile.whatsapp_contact.strip()
            if wa_val in text:
                text = text.replace(wa_val, "")
                had_phone = True
        if _PHONE_NUMBER_RE.search(text):
            text = _PHONE_NUMBER_RE.sub("", text)
            had_phone = True
        if had_phone:
            text = re.sub(r"[ \t]{2,}", " ", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            _warn("Удалён телефон/WhatsApp из письма (работодатель не запрашивал номер телефона)")

    # 1.2. Удаление непрошеных строк с желаемой зарплатой (если работодатель её не просил)
    if not vacancy_asks_for_salary(vacancy_description, apply_checklist):
        had_unsolicited_sal = False
        new_t = _UNSOLICITED_SALARY_LINE_RE.sub("", text)
        if new_t != text:
            had_unsolicited_sal = True
            text = new_t
        elif _UNSOLICITED_SALARY_INLINE_RE.search(text):
            _warn("В тексте письма упоминаются зарплатные ожидания, хотя работодатель их не запрашивал")
        if had_unsolicited_sal:
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            _warn("Удалена непрошеная строка с желаемой зарплатой (работодатель не спрашивал ожидания по ЗП)")

    # 1.3. Белый список URL: вычищаем выдуманные прямые ссылки на репозитории/проекты, которых нет в профиле
    bad_urls = detect_unauthorized_urls(text, profile=profile, vacancy_description=vacancy_description)
    if bad_urls:
        fallback_portfolio = (profile.portfolio_url.strip() if profile is not None else "")
        for bad_u in bad_urls:
            escaped_u = re.escape(bad_u)
            if fallback_portfolio and _canonicalize_url(fallback_portfolio) != _canonicalize_url(bad_u):
                # Если портфолио уже есть в письме, просто удаляем фейковую ссылку, иначе заменяем на портфолио
                if fallback_portfolio.lower() in text.lower():
                    text = re.sub(rf"\s*\(\s*(?:GitHub\s*:\s*)?{escaped_u}\s*\)", "", text, flags=re.IGNORECASE)
                    text = re.sub(rf"(?:GitHub\s*:\s*)?{escaped_u}", "", text, flags=re.IGNORECASE)
                else:
                    text = re.sub(escaped_u, fallback_portfolio, text, flags=re.IGNORECASE)
            else:
                text = re.sub(rf"\s*\(\s*(?:GitHub\s*:\s*)?{escaped_u}\s*\)", "", text, flags=re.IGNORECASE)
                text = re.sub(escaped_u, "", text, flags=re.IGNORECASE)
            _warn(f"Удалена ссылка «{bad_u}», которой нет в профиле/портфолио кандидата")
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\s+([,.;:!?])", r"\1", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

    # 2. Проверка (и при необходимости очистка) запрещённых проектов из excluded_projects_for_letters
    leaked = detect_excluded_projects(text, profile)
    if leaked:
        if strip_banned:
            text, removed = _strip_banned_project_mentions(text, leaked)
            if removed:
                _warn(
                    f"Удалено упоминание запрещённого проекта ({', '.join(removed)}) - проверь связность текста перед отправкой"
                )
        else:
            _warn(f"В письме упомянут запрещённый проект из бан-листа: {', '.join(leaked)}")

    # 2.5. Детерминированное исправление нарушений грамматического рода (female / male / neutral)
    text, gender_notes = fix_gender_mode_in_letter(text, profile)
    for g_note in gender_notes:
        _warn(g_note)

    # 3. Проверка завышения уровня языка сверх profile.languages
    for lang_w in detect_language_overclaims(text, profile):
        _warn(lang_w)

    # 4. Проверка заглушек вида [НАПИСАТЬ ОТ РУКИ: ...], [УКАЗАТЬ_EMAIL] и др.
    for ph in detect_letter_placeholders(text):
        if "указать_email" in ph.lower():
            _warn("Не заполнен email в тексте письма: [УКАЗАТЬ_EMAIL]")
        elif "написать от руки" in ph.lower():
            _warn(f"Нужно дописать вручную: {ph}")
        else:
            _warn(f"В письме осталась незаполненная заглушка: {ph}")

    return text, warnings


# Паттерны ложных утверждений в «Честной сверке» (honest_fit) для ai_assisted_stack
_AI_STACK_OVERCLAIM_RE = re.compile(
    r"(?:"
    r"подтверждён\w*\s+уверенн\w*\s+опыт\w*|"
    r"уверенн(?:ый|ое|ая|о)\s+(?:опыт|владени[ея]|знани[ея])|"
    r"сильн(?:ая|ой|ую)\s+баз(?:а|ой|у)|"
    r"подтверждён\w*\s+коммерческ\w*\s+опыт\w*\s+(?:в\s+)?разработк\w*"
    r")",
    re.IGNORECASE,
)


def _extract_ai_stack_tokens(profile: ProfileConfig | None) -> list[str]:
    if profile is None or not profile.skill_tiers.ai_assisted_stack:
        return [
            "typescript",
            "react",
            "fastapi",
            "python",
            "node.js",
            "nodejs",
            "next.js",
            "playwright",
            "pytest",
            "sqlite",
        ]
    tokens: list[str] = []
    for raw in profile.skill_tiers.ai_assisted_stack:
        for part in re.split(r"[,;/()]+", str(raw).lower()):
            p = part.strip()
            if len(p) >= 3 and p not in tokens:
                tokens.append(p)
    return tokens


def sanitize_honest_fit(honest_fit: list[str], profile: ProfileConfig | None = None) -> list[str]:
    """Исправляет в «Честной сверке» завышенные формулировки по ai_assisted_stack и вычищает жаргон."""
    if not honest_fit:
        return []
    ai_tokens = _extract_ai_stack_tokens(profile)
    cleaned: list[str] = []
    for raw_item in honest_fit:
        item = str(raw_item or "").strip()
        if not item:
            continue
        item = re.sub(r"\bAntigraded\b", "Antigravity", item, flags=re.IGNORECASE)
        item = re.sub(r"\bReact\s*19\b", "React", item, flags=re.IGNORECASE)
        item = re.sub(r"\bSQLite\s+WAL\b", "SQLite", item, flags=re.IGNORECASE)
        item = re.sub(r"\bPlaywright\s+E2E\b", "Playwright", item, flags=re.IGNORECASE)
        item = re.sub(r"\b(?:со|с)\s+стеклом\b", "со стеком", item, flags=re.IGNORECASE)

        low = item.lower()
        mentions_ai_stack = any(tok in low for tok in ai_tokens)
        if mentions_ai_stack and _AI_STACK_OVERCLAIM_RE.search(item):
            item = _AI_STACK_OVERCLAIM_RE.sub(
                "опыт сборки в проектах через ИИ-агентов (Cursor/Claude Code/Antigravity) с ручной проверкой (без коммерческой разработки с нуля)",
                item,
            )
            # Убираем случайный повтор «с ручной проверкой»
            item = re.sub(r"\s{2,}", " ", item).strip()
        cleaned.append(item[:360])
    return cleaned


class EditorRewriteResponse(BaseModel):
    """Схема ответа второго прохода «Строгий редактор-корректор»."""

    cover_letter: str = ""
    changes_made: list[str] = Field(default_factory=list)

    @field_validator("cover_letter", mode="before")
    @classmethod
    def norm_letter(cls, v: Any) -> str:
        return _normalize_letter_basic(v)

    @field_validator("changes_made", mode="before")
    @classmethod
    def norm_changes(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [x.strip(" -•") for x in v.splitlines() if x.strip(" -•")][:8]
        if isinstance(v, list):
            return [str(x).strip()[:200] for x in v if str(x).strip()][:8]
        return []


@dataclass
class LetterGuardResult:
    cover_letter: str
    llm_model: str
    initial_violations: list[str] = field(default_factory=list)
    remaining_violations: list[str] = field(default_factory=list)
    letter_warnings: list[str] = field(default_factory=list)
    editor_passes: int = 0
    requires_human_note: str | None = None


def _apply_deterministic_cleanup(
    letter: str,
    *,
    vacancy_description: str = "",
) -> str:
    """Страховочная детерминированная зачистка опечаток, жаргона и пропущенной заглушки «без ИИ»."""
    text = sanitize_ai_style_markers(letter)
    if not text:
        return ""
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\bSQLite\s+WAL\b", "SQLite", text, flags=re.IGNORECASE)
    text = re.sub(r"\bPlaywright\s+E2E\b", "Playwright", text, flags=re.IGNORECASE)
    text = re.sub(r"\bReact\s*19\b", "React", text, flags=re.IGNORECASE)
    text = re.sub(r"\bSSE[\s-]?стриминг\w*", "потоковую передачу данных", text, flags=re.IGNORECASE)
    text = re.sub(r"\b66[\s-]?модульн\w*\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[\u4e00-\u9fff]+", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    human_req = vacancy_requires_human_answer(vacancy_description)
    if human_req and not _MANUAL_PLACEHOLDER_RE.search(text):
        placeholder = (
            f"[НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя "
            f"(«{human_req}») - своими словами, без ИИ]"
        )
        # Вставляем перед блоком контактов/портфолио, если он есть внизу
        contact_m = re.search(r"\n\n(?=(?:Портфолио|Примеры|Ссылки|Telegram|Мой Telegram|Контакт))", text, re.IGNORECASE)
        if contact_m:
            idx = contact_m.start()
            text = f"{text[:idx]}\n\n{placeholder}{text[idx:]}"
        else:
            text = f"{text}\n\n{placeholder}"
    return text


def _build_editor_prompts(
    draft_letter: str,
    violations: list[str],
    *,
    vacancy_title: str,
    vacancy_company: str,
    vacancy_description: str,
    profile: ProfileConfig,
    human_req: str | None,
    learning_rules: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    st = profile.skill_tiers
    hands_on = "; ".join(st.hands_on_experience) if st.hands_on_experience else "ИТ-инфраструктура, поддержка, разбор логов и ручная проверка"
    ai_stack = ", ".join(st.ai_assisted_stack) if st.ai_assisted_stack else "Python, FastAPI, TypeScript, React, SQLite, боты"
    hard_no = "; ".join(st.hard_no_claims) if st.hard_no_claims else "коммерческий опыт разработки, роль архитектора/сеньора"
    cases_text = (profile.real_cases or "").strip()
    bank_text = (profile.projects_bank or "").strip()
    banned_projects = [str(x).strip() for x in (profile.excluded_projects_for_letters or []) if str(x).strip()]
    if banned_projects and bank_text:
        bank_lines = [ln for ln in bank_text.splitlines() if not any(b.lower() in ln.lower() for b in banned_projects)]
        bank_text = "\n".join(bank_lines).strip()

    extra_rules: list[str] = []
    for r in learning_rules or []:
        if isinstance(r, dict) and bool(r.get("enabled", True)):
            sc = str(r.get("scope") or "all").strip().lower()
            txt = str(r.get("rule_text") or "").strip()
            if txt and sc in ("letter", "all"):
                extra_rules.append(txt[:400])
    learning_hint = (
        "\n8. ВЫСОКОПРИОРИТЕТНЫЕ ПРАВИЛА ПОЛЬЗОВАТЕЛЯ:\n" + "\n".join(f"   - {x}" for x in extra_rules[:10])
        if extra_rules
        else ""
    )

    gm, eff_lang = _resolve_profile_gender_and_lang(profile)
    lang_editor_line = (
        "Ты - строгий редактор-корректор сопроводительных писем на деловом английском языке (business English).\n"
        if eff_lang == "en"
        else "Ты - строгий редактор-корректор сопроводительных писем на русском языке.\n"
    )
    if eff_lang == "en":
        gender_editor_rule = "   - Пиши на естественном деловом английском без канцелярита и длинных тире.\n"
    elif gm == "female":
        gender_editor_rule = "   - СТРОГО соблюдай ЖЕНСКИЙ грамматический род 1-го лица («работала», «готова», «вела», «собирала», «буду рада»).\n"
    elif gm == "male":
        gender_editor_rule = "   - СТРОГО соблюдай МУЖСКОЙ грамматический род 1-го лица («работал», «готов», «вёл», «собирал», «буду рад»).\n"
    elif gm == "neutral":
        gender_editor_rule = "   - СТРОГО соблюдай НЕЙТРАЛЬНУЮ/БЕЗЛИЧНУЮ подачу без родовых окончаний («есть опыт работы», «могу подключиться», «с интересом обсужу»).\n"
    else:
        gender_editor_rule = ""

    system_prompt = (
        f"{lang_editor_line}"
        "Твоя единственная задача - вычистить черновик письма от всех найденных нарушений честности, рода, пафоса, запрещённых проектов, выдуманных контактов, жаргона и опечаток.\n\n"
        "Верни СТРОГО валидный JSON-объект:\n"
        "{\n"
        '  "cover_letter": "исправленный живой и честный текст письма с абзацами \\\\n\\\\n",\n'
        '  "changes_made": ["краткий список исправлений"]\n'
        "}\n\n"
        "ЖЁСТКИЕ ПРАВИЛА ПРАВКИ:\n"
        "1. Убери КАЖДОЕ нарушение из переданного списка. Ни одного запрещённого слова, роли или проекта из бан-листа остаться не должно.\n"
        f"{gender_editor_rule}"
        "2. КОНТАКТЫ И ЯЗЫКИ: используй ТОЛЬКО точный email, Telegram, WhatsApp и портфолио из профиля. "
        "ЗАПРЕЩЕНО выдумывать email или оставлять кириллицу в email. Если email в профиле пуст, а вакансия просит почту — ставь строго [УКАЗАТЬ_EMAIL]. "
        "ЗАПРЕЩЕНО приписывать свободный уровень языка сверх profile.languages.\n"
        "3. Приземли формулировки до спокойного честного уровня:\n"
        "   - Запрещены слова/роли: «архитектор», «проектирую архитектуру», «проектировал я сам», «гарант качества», «код-ревьюер», "
        "«сильная база», «уверенно владею TypeScript/React/Python/FastAPI/Node», «в совершенстве», «на гребне волны».\n"
        "   - Стек из ai_assisted_stack подавай ТОЛЬКО честно: «собираю и довожу до запуска в связке с ИИ-агентами, понимаю общую логику, проверяю руками и тестами».\n"
        "4. Запрещён жаргон: SQLite WAL, Playwright E2E, Vitest, SSE-стриминг, 66-модульный, HTMX, React 19, Antigraded (пиши строго Antigravity).\n"
        "5. Если в черновике есть выдуманные технические истории (SQL-оконные функции, Raspberry Pi, ночные скрипты FFmpeg и т.п.) — "
        "удали выдумку и замени ТОЛЬКО на реальный случай из блока real_cases.\n"
        "6. Если в вакансии есть требование написать ответ «без ИИ» / от руки — НЕ выдумывай рассказ за кандидата, а обязательно оставь в нужном пункте явную заглушку:\n"
        "   [НАПИСАТЬ ОТ РУКИ: кратко опиши реальный пример по вопросу работодателя - ...]\n"
        "7. АНТИ-ИИ-МАРКЕР И ГИГИЕНА КОНТАКТОВ/ССЫЛОК:\n"
        "   - НИКОГДА не используй в тексте письма длинное тире (—) или среднее тире (–): используй обычный дефис (-), двоеточие или запятую.\n"
        "   - НИКОГДА не вставляй желаемую зарплату, если работодатель прямо не просил её в описании/чек-листе.\n"
        "   - НИКОГДА не вставляй телефон или WhatsApp, если работодатель прямо не просил номер телефона (по умолчанию только Email, Telegram и портфолио).\n"
        "   - НИКОГДА не выдумывай прямые URL на отдельные репозитории или проекты, которых нет в профиле.\n"
        "   - НИКОГДА не обещай нереалистичные сроки и не выдавай пет-проект за готовое коммерческое решение.\n"
        "8. Проверь грамотность русского языка (не допускай опечаток вроде «доводжу» вместо «довожу»), сохрани структуру, разбивку на абзацы (\\n\\n) и ответы на чек-лист вакансии."
        f"{learning_hint}"
    )

    contacts_parts: list[str] = []
    if profile.email.strip():
        contacts_parts.append(f"Email: {profile.email.strip()}")
    else:
        contacts_parts.append("Email: НЕ ЗАДАН (если требуется — ставь [УКАЗАТЬ_EMAIL])")
    if profile.portfolio_url.strip():
        contacts_parts.append(f"Портфолио: {profile.portfolio_url.strip()}")
    if profile.telegram_contact.strip():
        contacts_parts.append(f"Telegram: {profile.telegram_contact.strip()}")
    if profile.whatsapp_contact.strip():
        contacts_parts.append(f"WhatsApp: {profile.whatsapp_contact.strip()}")
    if profile.salary_expectation.strip():
        contacts_parts.append(f"Ориентир ЗП: {profile.salary_expectation.strip()}")

    user_parts = [
        f"ВАКАНСИЯ: {vacancy_title} | {vacancy_company}",
        "НАЙДЕННЫЕ НАРУШЕНИЯ В ЧЕРНОВИКЕ (ИСПРАВИТЬ ВСЕ 100%):\n" + "\n".join(f"- {v}" for v in violations),
        f"КАРТА ЧЕСТНОСТИ:\n- Опыт руками: {hands_on}\n- Стек через ИИ-агентов: {ai_stack}\n- Строго запрещено приписывать: {hard_no}",
    ]
    if banned_projects:
        user_parts.append(f"ЗАПРЕЩЁННЫЕ ПРОЕКТЫ (СТРОГО УДАЛИТЬ ИЗ ПИСЬМА): {', '.join(banned_projects)}")
    if profile.languages:
        user_parts.append("ЯЗЫКИ ПРОФИЛЯ:\n" + "\n".join(f"- {k}: {v}" for k, v in profile.languages.items()))
    if cases_text:
        user_parts.append(f"БАНК РЕАЛЬНЫХ СЛУЧАЕВ (real_cases — брать примеры ошибок агента ТОЛЬКО отсюда):\n{cases_text}")
    if bank_text:
        user_parts.append(f"РАЗРЕШЁННАЯ БАЗА ПРОЕКТОВ (projects_bank — брать описания проектов ТОЛЬКО отсюда):\n{bank_text[:2800]}")
    if contacts_parts:
        user_parts.append("КОНТАКТЫ ПРОФИЛЯ:\n" + "\n".join(contacts_parts))
    if human_req:
        user_parts.append(
            f"ТРЕБОВАНИЕ «БЕЗ ИИ» В ВАКАНСИИ: «{human_req}» — обязательно вставь заглушку [НАПИСАТЬ ОТ РУКИ: ...] вместо выдуманного ответа!"
        )
    if vacancy_description:
        user_parts.append(f"ФРАГМЕНТ КОНЦА ОПИСАНИЯ ВАКАНСИИ:\n{vacancy_description[-2000:]}")
    user_parts.append(f"ТЕКУЩИЙ ЧЕРНОВИК ПИСЬМА (ПЕРЕПИСАТЬ И ВЫЧИСТИТЬ):\n{draft_letter}")

    return system_prompt, "\n\n".join(user_parts)


def refine_cover_letter_with_editor(
    draft_letter: str,
    *,
    vacancy_title: str,
    vacancy_company: str,
    vacancy_description: str,
    profile: ProfileConfig,
    router: Any | None,
    initial_model: str = "",
    max_passes: int = 2,
    apply_checklist: list[str] | None = None,
    learning_rules: list[dict[str, Any]] | None = None,
) -> LetterGuardResult:
    """Проверяет письмо стоп-фильтром, при нарушениях запускает авто-повтор редактора и применяет Python-пост-валидатор."""
    current = _normalize_letter_basic(draft_letter)
    human_req = vacancy_requires_human_answer(vacancy_description)
    initial_violations = detect_cover_letter_violations(
        current,
        vacancy_description=vacancy_description,
        profile=profile,
        apply_checklist=apply_checklist,
    )
    if not initial_violations:
        cleaned = _apply_deterministic_cleanup(current, vacancy_description=vacancy_description)
        validated, warnings = validate_and_fix_cover_letter(
            cleaned,
            profile=profile,
            vacancy_description=vacancy_description,
            apply_checklist=apply_checklist,
        )
        return LetterGuardResult(
            cover_letter=validated[:3500],
            llm_model=initial_model,
            initial_violations=[],
            remaining_violations=[],
            letter_warnings=warnings,
            editor_passes=0,
            requires_human_note=human_req,
        )

    violations = list(initial_violations)
    used_model = initial_model
    editor_passes = 0

    if router is not None and getattr(router, "is_available", False) and current:
        editor_router = router.for_phase2() if hasattr(router, "for_phase2") else router
        for attempt in range(1, max(1, min(2, int(max_passes))) + 1):
            sys_p, usr_p = _build_editor_prompts(
                current,
                violations,
                vacancy_title=vacancy_title,
                vacancy_company=vacancy_company,
                vacancy_description=vacancy_description,
                profile=profile,
                human_req=human_req,
                learning_rules=learning_rules,
            )
            try:
                rewritten, meta = editor_router.complete_structured(sys_p, usr_p, EditorRewriteResponse)
            except Exception as exc:
                logger.warning(
                    "Редактор-чистильщик (проход %d) не смог перезаписать письмо для '%s': %s",
                    attempt,
                    vacancy_title[:50],
                    exc,
                )
                break

            candidate = _normalize_letter_basic(rewritten.cover_letter)
            if not candidate:
                break
            editor_passes += 1
            current = candidate
            if getattr(meta, "provider", "") and getattr(meta, "model", ""):
                used_model = f"{meta.provider}:{meta.model}"

            violations = detect_cover_letter_violations(
                current,
                vacancy_description=vacancy_description,
                profile=profile,
                apply_checklist=apply_checklist,
            )
            logger.info(
                "Редактор-чистильщик проход %d для '%s': модель=%s, осталось нарушений=%d",
                attempt,
                vacancy_title[:45],
                used_model,
                len(violations),
            )
            if not violations:
                break

    # Финальная детерминированная страховка: опечатки, email, бан-лист проектов и сбор letter_warnings
    current = _apply_deterministic_cleanup(current, vacancy_description=vacancy_description)
    current, warnings = validate_and_fix_cover_letter(
        current,
        profile=profile,
        vacancy_description=vacancy_description,
        apply_checklist=apply_checklist,
    )
    remaining = detect_cover_letter_violations(
        current,
        vacancy_description=vacancy_description,
        profile=profile,
        apply_checklist=apply_checklist,
    )
    for rem in remaining:
        if rem not in warnings:
            warnings.append(rem[:300])
    return LetterGuardResult(
        cover_letter=current[:3500],
        llm_model=used_model,
        initial_violations=initial_violations,
        remaining_violations=remaining,
        letter_warnings=warnings,
        editor_passes=editor_passes,
        requires_human_note=human_req,
    )
