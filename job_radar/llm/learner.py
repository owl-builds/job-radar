"""Трёхконтурная система автоматического самообучения радара (v10):
1) Локальный BM25 Few-Shot Retrieval по прошлым решениям + фоновая авто-рефлексия по воронке;
2) Diff-Learning по вставленному/отредактированному эталонному письму + Golden Few-Shot база;
3) Импорт и консолидация многострочного «Разбора ошибок от умного AI» (Mentor Critique).
"""

from __future__ import annotations

import logging
import math
import re
import threading
from collections import Counter
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from job_radar.config_schema import ProfileConfig
from job_radar.db import VALID_LEARNING_SCOPES, VacancyDB
from job_radar.llm.letter_guard import (
    detect_excluded_projects,
    detect_invalid_emails,
    detect_language_overclaims,
    detect_letter_placeholders,
)
from job_radar.llm.router import LLMRouter
from job_radar.sources.base import Vacancy

logger = logging.getLogger(__name__)

MAX_ACTIVE_LEARNING_RULES = 15
AUTO_REFLECTION_THRESHOLD = 5

_LOCKS_GUARD = threading.Lock()
_REFLECTION_LOCKS: dict[str, threading.Lock] = {}

_TOKEN_RE = re.compile(r"[a-zа-я0-9+#._-]{2,}", re.IGNORECASE)

_BM25_STOPWORDS: frozenset[str] = frozenset(
    {
        "и", "в", "во", "на", "с", "со", "по", "для", "от", "до", "из", "за", "при", "под", "над",
        "не", "ни", "но", "а", "или", "ли", "же", "бы", "то", "что", "как", "где", "когда", "кто",
        "это", "эта", "этот", "эти", "все", "всё", "вся", "весь", "его", "ее", "её", "их", "мы",
        "вы", "ты", "он", "она", "они", "нам", "вам", "нас", "вас", "уже", "еще", "ещё", "также",
        "опыт", "работы", "работа", "работать", "команда", "команду", "команде", "компания", "компании",
        "требования", "обязанности", "условия", "задачи", "будет", "плюсом", "нужно", "умение", "знание",
        "лет", "год", "года", "наш", "наша", "наши", "ваш", "ваша", "ваши", "быть", "может", "очень",
        "the", "and", "for", "with", "from", "into", "that", "this", "have", "has", "are", "was", "were",
        "will", "can", "you", "your", "our", "team", "work", "working", "experience", "years", "job", "role",
    }
)

_RU_SUFFIXES: tuple[str, ...] = (
    "остями", "ениями", "аниями", "иями", "ями", "ами",
    "ого", "его", "ому", "ему", "ыми", "ими", "ение", "ание", "ость",
    "ать", "ять", "ить", "ова", "ева", "ика", "ики", "ику", "ике",
    "ая", "яя", "ое", "ее", "ые", "ие", "ой", "ей", "ую", "юю",
    "ом", "ем", "ах", "ях", "ов", "ев", "ам", "ям", "ии", "ия", "ий", "ый",
)

_POSITIVE_DECISIONS = frozenset({"applied", "interview", "offer"})
_NEGATIVE_DECISIONS = frozenset({"rejected", "irrelevant", "skipped", "hidden"})

_DECISION_LABELS_RU: dict[str, str] = {
    "applied": "Откликнулся",
    "interview": "Диалог / интервью",
    "offer": "Оффер",
    "rejected": "❌ Отказ",
    "irrelevant": "🚫 Мимо",
    "skipped": "🚫 Мимо",
    "hidden": "🚫 Мимо",
}


def _get_profile_reflection_lock(profile_id: str) -> threading.Lock:
    pid = str(profile_id or "default").strip() or "default"
    with _LOCKS_GUARD:
        lock = _REFLECTION_LOCKS.get(pid)
        if lock is None:
            lock = threading.Lock()
            _REFLECTION_LOCKS[pid] = lock
        return lock


def _stem_token(tok: str) -> str:
    """Лёгкая нормализация токена (обрезка частых русских окончаний для устойчивого BM25)."""
    clean = tok.strip("._-").lower().replace("ё", "е")
    if len(clean) < 2 or clean.isdigit():
        return ""
    if clean in _BM25_STOPWORDS:
        return ""
    # Для кириллических слов длины >= 6 аккуратно отрезаем типичный суффикс/окончание
    if len(clean) >= 6 and re.fullmatch(r"[а-я0-9-]+", clean):
        for suf in _RU_SUFFIXES:
            if clean.endswith(suf) and len(clean) - len(suf) >= 4:
                return clean[: -len(suf)]
        return clean[:-1] if len(clean) >= 7 else clean
    return clean


def tokenize_for_bm25(text: str) -> list[str]:
    """Разбивает текст на нормализованные смысловые токены для локального поиска."""
    if not text:
        return []
    norm = str(text).lower().replace("ё", "е")
    out: list[str] = []
    for raw_tok in _TOKEN_RE.findall(norm):
        st = _stem_token(raw_tok)
        if st and st not in _BM25_STOPWORDS:
            out.append(st)
    return out


def extract_vacancy_keywords_text(
    title: str,
    company: str = "",
    description: str = "",
    summary: str = "",
    *,
    max_tokens: int = 45,
) -> str:
    """Собирает компактную строку ключевых токенов вакансии для сохранения в letter_examples."""
    weighted_tokens = (
        tokenize_for_bm25(title) * 3
        + tokenize_for_bm25(company)
        + tokenize_for_bm25(summary) * 2
        + tokenize_for_bm25((description or "")[:2500])
    )
    if not weighted_tokens:
        return ""
    counts = Counter(weighted_tokens)
    top = [tok for tok, _ in counts.most_common(max(5, int(max_tokens)))]
    return " ".join(top)[:1500]


def _extract_vacancy_fields(vac: Vacancy | dict[str, Any]) -> dict[str, Any]:
    if isinstance(vac, Vacancy):
        return {
            "id": None,
            "source": vac.source,
            "external_id": vac.external_id,
            "url": vac.url,
            "title": vac.title,
            "company": vac.company,
            "summary": "",
            "description": vac.description,
        }
    return {
        "id": vac.get("id"),
        "source": str(vac.get("source") or ""),
        "external_id": str(vac.get("external_id") or ""),
        "url": str(vac.get("url") or ""),
        "title": str(vac.get("title") or ""),
        "company": str(vac.get("company") or ""),
        "summary": str(vac.get("summary") or ""),
        "description": str(vac.get("description") or ""),
    }


def _build_vacancy_bm25_tokens(fields: dict[str, Any]) -> list[str]:
    """Строит взвешенный мешок токенов вакансии (заголовок x3, выжимка x2, компания x1, описание x1)."""
    title_toks = tokenize_for_bm25(str(fields.get("title") or ""))
    comp_toks = tokenize_for_bm25(str(fields.get("company") or ""))
    sum_toks = tokenize_for_bm25(str(fields.get("summary") or ""))
    desc_toks = tokenize_for_bm25(str(fields.get("description") or "")[:2500])
    return title_toks * 3 + sum_toks * 2 + comp_toks + desc_toks


def _bm25_scores(query_tokens: list[str], docs_tokens: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> list[float]:
    """Вычисляет оценки Okapi BM25 для списка документов на чистом Python."""
    n_docs = len(docs_tokens)
    if not query_tokens or n_docs == 0:
        return [0.0] * n_docs

    doc_lens = [len(d) for d in docs_tokens]
    avgdl = (sum(doc_lens) / n_docs) if n_docs else 1.0
    if avgdl <= 0:
        avgdl = 1.0

    q_counts = Counter(query_tokens)
    unique_q = list(q_counts.keys())

    df: dict[str, int] = {t: 0 for t in unique_q}
    doc_counters: list[Counter[str]] = []
    for d in docs_tokens:
        c = Counter(d)
        doc_counters.append(c)
        for t in unique_q:
            if t in c:
                df[t] += 1

    idf: dict[str, float] = {}
    for t in unique_q:
        n_q = df[t]
        idf[t] = math.log(1.0 + (n_docs - n_q + 0.5) / (n_q + 0.5))

    scores: list[float] = []
    for idx, c in enumerate(doc_counters):
        dl = doc_lens[idx]
        if dl == 0:
            scores.append(0.0)
            continue
        s = 0.0
        norm_denom_part = k1 * (1.0 - b + b * (dl / avgdl))
        for t, q_w in q_counts.items():
            tf = c.get(t, 0)
            if tf <= 0:
                continue
            num = tf * (k1 + 1.0)
            denom = tf + norm_denom_part
            s += idf[t] * (num / denom) * (1.0 + 0.25 * (q_w - 1))
        scores.append(s)
    return scores


# =====================================================================
# КОНТУР 1A: Локальный Few-Shot Retrieval по прошлым решениям кандидата
# =====================================================================


def _classify_decision(row: dict[str, Any]) -> tuple[str, str]:
    """Возвращает ('positive' | 'negative' | '', читаемая_метка) для строки вакансии."""
    u_status = str(row.get("user_status") or "").strip().lower()
    u_stage = str(row.get("user_stage") or "").strip().lower()
    raw_status = str(row.get("status") or "").strip().lower()

    effective = u_status
    if effective in ("", "new"):
        if u_stage in ("applied", "interview", "offer", "rejected", "hidden"):
            effective = "irrelevant" if u_stage == "hidden" else u_stage
        elif raw_status == "skipped":
            effective = "skipped"

    if effective in _POSITIVE_DECISIONS:
        return "positive", _DECISION_LABELS_RU.get(effective, effective)
    if effective in _NEGATIVE_DECISIONS:
        return "negative", _DECISION_LABELS_RU.get(effective, "🚫 Мимо")
    return "", ""


def find_similar_feedback_vacancies(
    target_vacancy: Vacancy | dict[str, Any],
    decided_vacancies: list[dict[str, Any]],
    *,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Ищет 2–3 наиболее похожие оценённые пользователем вакансии (BM25, 0 вызовов API)."""
    if not decided_vacancies or top_k <= 0:
        return []

    target = _extract_vacancy_fields(target_vacancy)
    q_tokens = _build_vacancy_bm25_tokens(target)
    if not q_tokens:
        return []

    candidates: list[tuple[dict[str, Any], str, str]] = []
    docs_tokens: list[list[str]] = []

    t_id = target.get("id")
    t_url = str(target.get("url") or "").strip()
    t_src_ext = (str(target.get("source") or "").strip(), str(target.get("external_id") or "").strip())

    for row in decided_vacancies:
        if not isinstance(row, dict):
            continue
        if t_id is not None and row.get("id") is not None and int(row["id"]) == int(t_id):
            continue
        r_url = str(row.get("url") or "").strip()
        if t_url and r_url and t_url == r_url:
            continue
        r_src_ext = (str(row.get("source") or "").strip(), str(row.get("external_id") or "").strip())
        if t_src_ext[0] and t_src_ext[1] and t_src_ext == r_src_ext:
            continue

        kind, label = _classify_decision(row)
        if not kind:
            continue

        f = _extract_vacancy_fields(row)
        toks = _build_vacancy_bm25_tokens(f)
        if not toks:
            continue
        candidates.append((row, kind, label))
        docs_tokens.append(toks)

    if not candidates:
        return []

    scores = _bm25_scores(q_tokens, docs_tokens)
    ranked = sorted(
        [(scores[i], i) for i in range(len(candidates)) if scores[i] > 0.35],
        key=lambda pair: pair[0],
        reverse=True,
    )
    if not ranked:
        return []

    limit = max(1, min(5, int(top_k)))
    best_score = ranked[0][0]
    min_viable = best_score * 0.32

    picked_indices: list[int] = []
    # Стараемся показать сбалансированно и позитивный, и негативный прецедент, если оба достаточно близки
    if limit >= 2:
        top_pos = next((idx for sc, idx in ranked if sc >= min_viable and candidates[idx][1] == "positive"), None)
        top_neg = next((idx for sc, idx in ranked if sc >= min_viable and candidates[idx][1] == "negative"), None)
        if top_pos is not None and top_neg is not None:
            if scores[top_pos] >= scores[top_neg]:
                picked_indices.extend([top_pos, top_neg])
            else:
                picked_indices.extend([top_neg, top_pos])

    for sc, idx in ranked:
        if len(picked_indices) >= limit:
            break
        if sc < min_viable and picked_indices:
            break
        if idx not in picked_indices:
            picked_indices.append(idx)

    out: list[dict[str, Any]] = []
    for idx in picked_indices[:limit]:
        row, kind, label = candidates[idx]
        reason = str(
            row.get("feedback_reason")
            or row.get("skip_reason")
            or row.get("user_notes")
            or ""
        ).strip()
        out.append(
            {
                "id": row.get("id"),
                "title": str(row.get("title") or "").strip()[:140],
                "company": str(row.get("company") or "Не указана").strip()[:100],
                "bot_score": int(row.get("score") or 0),
                "decision_kind": kind,
                "decision_label": label,
                "user_status": str(row.get("user_status") or ""),
                "reason": reason[:220],
                "summary": str(row.get("summary") or "").strip()[:180],
                "similarity": round(float(scores[idx]), 2),
            }
        )
    return out


def format_similar_feedback_for_prompt(similar_items: list[dict[str, Any]]) -> str:
    """Форматирует локально найденные похожие прецеденты решений кандидата для промпта Фазы 1."""
    if not similar_items:
        return ""
    lines = [
        "ЛОКАЛЬНЫЙ ПОИСК ПОХОЖИХ ПРЕЦЕДЕНТОВ ИЗ ИСТОРИИ РЕШЕНИЙ КАНДИДАТА "
        "(учитывай реальную реакцию пользователя на близкие по сути вакансии):"
    ]
    for item in similar_items[:4]:
        title = str(item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        bot_score = int(item.get("bot_score") or 0)
        label = str(item.get("decision_label") or "").strip()
        reason = str(item.get("reason") or "").strip()
        kind = str(item.get("decision_kind") or "")
        hint = "позитивный ориентир" if kind == "positive" else "негативный сигнал — снижай балл аналогичным"
        reason_part = f" | Причина/заметка: {reason}" if reason else ""
        lines.append(
            f"- «{title}» ({company}) — балл бота был {bot_score}, решение кандидата: {label} ({hint}){reason_part}"
        )
    return "\n".join(lines)


# =====================================================================
# Поиск похожих эталонных писем (Golden Few-Shot для Фазы 2)
# =====================================================================


def find_similar_letter_examples(
    target_vacancy: Vacancy | dict[str, Any],
    letter_examples: list[dict[str, Any]],
    *,
    top_k: int = 2,
) -> list[dict[str, Any]]:
    """Подбирает 1–2 наиболее похожих эталонных письма профиля (по токенам вакансии либо последние 2 при малой базе)."""
    if not letter_examples or top_k <= 0:
        return []
    limit = max(1, min(3, int(top_k)))
    valid_examples = [ex for ex in letter_examples if isinstance(ex, dict) and str(ex.get("golden_letter") or "").strip()]
    if not valid_examples:
        return []
    if len(valid_examples) <= limit:
        return valid_examples[:limit]

    target = _extract_vacancy_fields(target_vacancy)
    q_tokens = _build_vacancy_bm25_tokens(target)
    if not q_tokens:
        return valid_examples[:limit]

    docs_tokens: list[list[str]] = []
    for ex in valid_examples:
        toks = (
            tokenize_for_bm25(str(ex.get("vacancy_title") or "")) * 3
            + tokenize_for_bm25(str(ex.get("company") or ""))
            + tokenize_for_bm25(str(ex.get("keywords_text") or "")) * 2
            + tokenize_for_bm25(str(ex.get("learned_summary") or ""))
        )
        docs_tokens.append(toks)

    scores = _bm25_scores(q_tokens, docs_tokens)
    ranked_idx = [i for sc, i in sorted(((scores[i], i) for i in range(len(valid_examples))), reverse=True) if sc > 0.1]

    picked: list[dict[str, Any]] = [valid_examples[i] for i in ranked_idx[:limit]]
    if len(picked) < limit:
        picked_ids = {id(x) for x in picked}
        for ex in valid_examples:
            if id(ex) not in picked_ids:
                picked.append(ex)
                picked_ids.add(id(ex))
            if len(picked) >= limit:
                break
    return picked[:limit]


# =====================================================================
# Общие схемы и безопасный консолидатор правил (<= 15, защита manual)
# =====================================================================


class RuleDiffOp(BaseModel):
    action: Literal["add", "update", "disable"] = "add"
    rule_id: int | None = None
    scope: Literal["scoring", "audit", "letter", "all"] = "all"
    rule_text: str = ""
    duplicate_of_id: int | None = None

    @field_validator("action", mode="before")
    @classmethod
    def _norm_action(cls, v: Any) -> str:
        low = str(v or "add").strip().lower()
        if low in ("add", "create", "new"):
            return "add"
        if low in ("update", "edit", "merge", "replace"):
            return "update"
        if low in ("disable", "delete", "remove", "deactivate"):
            return "disable"
        return "add"

    @field_validator("scope", mode="before")
    @classmethod
    def _norm_scope(cls, v: Any) -> str:
        low = str(v or "all").strip().lower()
        return low if low in VALID_LEARNING_SCOPES else "all"

    @field_validator("rule_text", mode="before")
    @classmethod
    def _clean_text(cls, v: Any) -> str:
        return re.sub(r"\s+", " ", str(v or "")).strip()[:550]


class ConsolidationLLMResponse(BaseModel):
    summary: str = Field(default="")
    operations: list[RuleDiffOp] = Field(default_factory=list)


def _rule_token_set(text: str) -> set[str]:
    return set(tokenize_for_bm25(text))


def _rules_similarity(text_a: str, text_b: str) -> float:
    norm_a = re.sub(r"\s+", " ", str(text_a or "").lower().replace("ё", "е")).strip(" .,;:-")
    norm_b = re.sub(r"\s+", " ", str(text_b or "").lower().replace("ё", "е")).strip(" .,;:-")
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b or norm_a in norm_b or norm_b in norm_a:
        if min(len(norm_a), len(norm_b)) >= 24:
            return 0.95
        if norm_a == norm_b:
            return 1.0
    set_a = _rule_token_set(norm_a)
    set_b = _rule_token_set(norm_b)
    if not set_a or not set_b:
        return 0.0
    inter = len(set_a & set_b)
    union = len(set_a | set_b)
    return inter / union if union else 0.0


def _scopes_compatible(scope_a: str, scope_b: str) -> bool:
    sa = str(scope_a or "all").lower()
    sb = str(scope_b or "all").lower()
    return sa == sb or sa == "all" or sb == "all"


def enforce_active_rules_limit(
    db: VacancyDB,
    profile_id: str,
    *,
    max_active: int = MAX_ACTIVE_LEARNING_RULES,
) -> int:
    """Детерминированно дедуплицирует активные правила и удерживает пул <= max_active без потери уникальных manual-правил."""
    disabled_count = 0
    active = db.list_learning_rules(profile_id, enabled_only=True, limit=200)
    if not active:
        return 0

    # 1. Отключаем явные дубли (среди пары оставляем более свежее или manual-правило)
    # list_learning_rules возвращает в порядке id DESC (свежие первыми)
    kept: list[dict[str, Any]] = []
    for r in active:
        rid = int(r["id"])
        r_txt = str(r.get("rule_text") or "")
        r_sc = str(r.get("scope") or "all")
        r_orig = str(r.get("origin") or "manual")
        dup_target: dict[str, Any] | None = None
        for k in kept:
            if _scopes_compatible(r_sc, str(k.get("scope") or "all")):
                sim = _rules_similarity(r_txt, str(k.get("rule_text") or ""))
                if sim >= 0.80:
                    dup_target = k
                    break
        if dup_target is not None:
            # Если текущее r — manual, а оставленное dup_target — авто, и они почти идентичны, сохраняем manual!
            if r_orig == "manual" and str(dup_target.get("origin") or "manual") != "manual":
                db.update_learning_rule(int(dup_target["id"]), enabled=False)
                kept.remove(dup_target)
                kept.append(r)
                disabled_count += 1
            else:
                db.update_learning_rule(rid, enabled=False)
                disabled_count += 1
        else:
            kept.append(r)

    # 2. Если активных всё ещё > max_active — отключаем самые старые НЕ-ручные (origin != 'manual') правила
    if len(kept) > max_active:
        auto_candidates = [
            r for r in kept if str(r.get("origin") or "manual") != "manual"
        ]
        # Сортируем от старых к новым по updated_at, затем по id
        auto_candidates.sort(key=lambda x: (str(x.get("updated_at") or ""), int(x["id"])))
        excess = len(kept) - max_active
        for r in auto_candidates[:excess]:
            db.update_learning_rule(int(r["id"]), enabled=False)
            disabled_count += 1

    return disabled_count


def _apply_rule_diff_operations(
    db: VacancyDB,
    profile_id: str,
    operations: list[RuleDiffOp],
    *,
    origin: str,
    source_vacancy_id: int | None = None,
    max_active: int = MAX_ACTIVE_LEARNING_RULES,
) -> dict[str, Any]:
    """Безопасно применяет операции add/update/disable от LLM с защитой manual-правил и лимитом <= 15."""
    existing_all = db.list_learning_rules(profile_id, enabled_only=False, limit=200)
    by_id: dict[int, dict[str, Any]] = {int(r["id"]): r for r in existing_all}

    added: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    disabled_ids: set[int] = set()

    for op in operations:
        if op.action == "add":
            if not op.rule_text:
                continue
            # Проверяем, нет ли уже очень похожего активного правила, чтобы обновить его вместо создания дубля
            active_now = db.list_learning_rules(profile_id, enabled_only=True, limit=200)
            best_match: dict[str, Any] | None = None
            best_sim = 0.0
            for cur in active_now:
                if _scopes_compatible(op.scope, str(cur.get("scope") or "all")):
                    sim = _rules_similarity(op.rule_text, str(cur.get("rule_text") or ""))
                    if sim > best_sim:
                        best_sim = sim
                        best_match = cur

            if best_match is not None and best_sim >= 0.72:
                cur_id = int(best_match["id"])
                cur_orig = str(best_match.get("origin") or "manual")
                # Если существующее правило manual и новое почти такое же (>= 0.85) — не перезаписываем ручную формулировку
                if cur_orig == "manual" and best_sim >= 0.85:
                    continue
                preserved_origin = "manual" if cur_orig == "manual" else origin
                merged_scope = (
                    "all"
                    if best_match.get("scope") != op.scope and "all" in (best_match.get("scope"), op.scope)
                    else op.scope
                )
                upd = db.update_learning_rule(
                    cur_id,
                    rule_text=op.rule_text,
                    scope=merged_scope,
                    enabled=True,
                    origin=preserved_origin,
                )
                if upd:
                    by_id[cur_id] = upd
                    updated.append(upd)
            else:
                before_ids = {int(r["id"]) for r in active_now}
                created = db.add_learning_rule(
                    profile_id,
                    op.rule_text,
                    scope=op.scope,
                    source_vacancy_id=source_vacancy_id,
                    enabled=True,
                    origin=origin,
                )
                cid = int(created["id"])
                if not created.get("enabled"):
                    created = db.update_learning_rule(cid, enabled=True, origin=origin) or created
                by_id[cid] = created
                if cid not in before_ids:
                    added.append(created)
                else:
                    updated.append(created)

        elif op.action == "update":
            if op.rule_id is None or int(op.rule_id) not in by_id or not op.rule_text:
                if op.rule_text:
                    # Если LLM указала несуществующий id, обрабатываем как умный add
                    created = db.add_learning_rule(
                        profile_id,
                        op.rule_text,
                        scope=op.scope,
                        source_vacancy_id=source_vacancy_id,
                        enabled=True,
                        origin=origin,
                    )
                    added.append(created)
                    by_id[int(created["id"])] = created
                continue
            target_id = int(op.rule_id)
            target_rule = by_id[target_id]
            target_orig = str(target_rule.get("origin") or "manual")
            # Ручное правило разрешено мягко уточнить с сохранением origin='manual' только если не теряется суть,
            # но безопаснее сохранять его метку 'manual'
            new_origin = "manual" if target_orig == "manual" else origin
            upd = db.update_learning_rule(
                target_id,
                rule_text=op.rule_text,
                scope=op.scope,
                enabled=True,
                origin=new_origin,
            )
            if upd:
                by_id[target_id] = upd
                updated.append(upd)

        elif op.action == "disable":
            if op.rule_id is None or int(op.rule_id) not in by_id:
                continue
            target_id = int(op.rule_id)
            target_rule = by_id[target_id]
            target_orig = str(target_rule.get("origin") or "manual")
            if target_orig == "manual":
                # СТРОГАЯ ЗАЩИТА: manual-правило можно отключить ТОЛЬКО если среди других активных правил есть его полный дубль
                active_others = [
                    r for r in db.list_learning_rules(profile_id, enabled_only=True, limit=200)
                    if int(r["id"]) != target_id
                ]
                has_full_dup = any(
                    _rules_similarity(str(target_rule.get("rule_text") or ""), str(other.get("rule_text") or "")) >= 0.80
                    for other in active_others
                )
                if not has_full_dup:
                    continue
            upd = db.update_learning_rule(target_id, enabled=False)
            if upd:
                by_id[target_id] = upd
                disabled_ids.add(target_id)

    extra_disabled = enforce_active_rules_limit(db, profile_id, max_active=max_active)
    active_after = db.list_learning_rules(profile_id, enabled_only=True, limit=50)
    return {
        "rules_added": added,
        "rules_updated": updated,
        "rules_disabled_count": len(disabled_ids) + extra_disabled,
        "active_rules": active_after,
    }


def _format_existing_rules_for_llm(rules: list[dict[str, Any]]) -> str:
    if not rules:
        return "(пока нет активных правил)"
    lines: list[str] = []
    for r in rules:
        if not r.get("enabled", True):
            continue
        lines.append(
            f"- [id={r['id']} | scope={r.get('scope', 'all')} | origin={r.get('origin', 'manual')}] {r.get('rule_text', '')}"
        )
    return "\n".join(lines) if lines else "(пока нет активных правил)"


# =====================================================================
# КОНТУР 1B: Авто-рефлексия по истории решений (run_auto_reflection)
# =====================================================================


def run_auto_reflection(
    db: VacancyDB,
    profile: ProfileConfig,
    router: LLMRouter | None,
    *,
    max_active_rules: int = MAX_ACTIVE_LEARNING_RULES,
    wait_lock: bool = True,
    on_rules_changed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Осмысляет свежие пользовательские решения по вакансиям и консолидирует пул правил (<= 15)."""
    lock = _get_profile_reflection_lock(profile.id)
    acquired = lock.acquire(blocking=wait_lock)
    if not acquired:
        return {
            "ok": False,
            "busy": True,
            "summary": "Рефлексия для этого профиля уже выполняется в фоне.",
            "rules_added": [],
            "rules_updated": [],
            "rules_disabled_count": 0,
            "active_rules": db.list_learning_rules(profile.id, enabled_only=True, limit=50),
            "unreflected_count": db.get_unreflected_feedback_count(profile.id),
        }

    try:
        decided = db.get_decided_vacancies(profile.id, limit=30)
        if not decided:
            return {
                "ok": False,
                "summary": "Пока нет размеченных вакансий (Откликнулся / Диалог / Оффер / Отказ / Мимо) для осмысления.",
                "rules_added": [],
                "rules_updated": [],
                "rules_disabled_count": 0,
                "active_rules": db.list_learning_rules(profile.id, enabled_only=True, limit=50),
                "unreflected_count": db.get_unreflected_feedback_count(profile.id),
            }

        if router is None or not router.is_available:
            raise RuntimeError("Нет доступного LLM-провайдера для рефлексии истории решений.")

        current_rules = db.list_learning_rules(profile.id, enabled_only=True, limit=50)
        history_lines: list[str] = []
        for row in decided[:25]:
            kind, label = _classify_decision(row)
            if not kind:
                continue
            reason = str(row.get("feedback_reason") or row.get("user_notes") or "").strip()
            reason_str = f" | Причина/комментарий: {reason}" if reason else ""
            history_lines.append(
                f"- [{label}] «{row.get('title')}» ({row.get('company')}) | Балл бота: {row.get('score')} | "
                f"Суть: {str(row.get('summary') or '')[:160]}{reason_str}"
            )

        sys_prompt = (
            "Ты — аналитик самообучения персонального ИИ-радара вакансий.\n"
            "Проанализируй свежие решения кандидата по вакансиям (куда он реально откликнулся/вышел в диалог, "
            "а что отправил в «Мимо» или «Отказ», особенно где балл бота расходился с решением человека) "
            "и обнови список правил обучения `learning_rules`.\n\n"
            "Верни СТРОГО валидный JSON-объект:\n"
            "{\n"
            '  "summary": "1-2 коротких предложения на русском: какие главные закономерности выявлены и как обновлены правила",\n'
            '  "operations": [\n'
            "    {\n"
            '      "action": "add | update | disable",\n'
            '      "rule_id": null,\n'
            '      "scope": "scoring | audit | letter | all",\n'
            '      "rule_text": "чёткое обобщённое правило в 1 предложение без привязки к одной компании",\n'
            '      "duplicate_of_id": null\n'
            "    }\n"
            "  ]\n"
            "}\n\n"
            "ЖЁСТКИЕ ИНВАРИАНТЫ КОНСОЛИДАЦИИ:\n"
            f"1. Держи общее число активных правил компактным — НЕ БОЛЕЕ {max_active_rules} штук!\n"
            "2. НЕ ПЛОДИ ДУБЛИ: если новый вывод пересекается с существующим правилом — используй `update` с его `rule_id`, объединяя формулировку.\n"
            "3. ЗАЩИТА РУЧНЫХ ПРАВИЛ: ЗАПРЕЩЕНО делать `disable` для правил с `origin=manual`, если только они не являются 100% дублем другого активного правила.\n"
            "4. Формулируй правила конкретно и переиспользуемо (про тип задач, стек, язык, условия, честность), а не про единичное название фирмы.\n"
            "5. Если текущие правила уже полностью покрывают историю решений — верни `operations: []` и краткий `summary`."
        )
        user_prompt = (
            f"ПРОФИЛЬ КАНДИДАТА: {profile.name}\n"
            f"Кратко о кандидате: {(profile.bio or '')[:600]}\n\n"
            f"ТЕКУЩИЕ АКТИВНЫЕ ПРАВИЛА ОБУЧЕНИЯ ({len(current_rules)} шт.):\n"
            f"{_format_existing_rules_for_llm(current_rules)}\n\n"
            f"СВЕЖАЯ ИСТОРИЯ РЕШЕНИЙ ПОЛЬЗОВАТЕЛЯ ({len(history_lines)} шт.):\n"
            + "\n".join(history_lines)
        )

        p2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
        parsed, _ = p2_router.complete_structured(sys_prompt, user_prompt, ConsolidationLLMResponse)

        diff_res = _apply_rule_diff_operations(
            db,
            profile.id,
            parsed.operations,
            origin="auto_reflection",
            max_active=max_active_rules,
        )
        db.reset_unreflected_feedback_count(profile.id)
        if on_rules_changed is not None:
            try:
                on_rules_changed()
            except Exception as sync_exc:
                logger.warning("Не удалось синхронизировать YAML после авто-рефлексии: %s", sync_exc)

        return {
            "ok": True,
            "summary": (parsed.summary or "История решений проанализирована, правила актуализированы.").strip(),
            **diff_res,
            "unreflected_count": 0,
        }
    finally:
        lock.release()


def maybe_trigger_auto_reflection_async(
    db: VacancyDB,
    profile: ProfileConfig,
    router: LLMRouter | None,
    *,
    threshold: int = AUTO_REFLECTION_THRESHOLD,
    on_rules_changed: Callable[[], None] | None = None,
) -> bool:
    """Если накопилось >= threshold новых решений, запускает фоновую LLM-рефлексию без блокировки UI."""
    if router is None or not router.is_available:
        return False
    cnt = db.get_unreflected_feedback_count(profile.id)
    if cnt < max(1, int(threshold)):
        return False

    lock = _get_profile_reflection_lock(profile.id)
    if lock.locked():
        return False

    def _worker() -> None:
        try:
            res = run_auto_reflection(
                db,
                profile,
                router,
                wait_lock=False,
                on_rules_changed=on_rules_changed,
            )
            if res.get("ok"):
                logger.info(
                    "[%s] Фоновая авто-рефлексия завершена (+%d / ~%d правил): %s",
                    profile.id,
                    len(res.get("rules_added") or []),
                    len(res.get("rules_updated") or []),
                    res.get("summary") or "",
                )
        except Exception as exc:
            logger.warning("[%s] Сбой фоновой авто-рефлексии: %s", profile.id, exc)

    t = threading.Thread(target=_worker, name=f"auto-reflect-{profile.id}", daemon=True)
    t.start()
    return True


# =====================================================================
# КОНТУР 2: Обучение по вставленному эталонному письму (Diff-Learning)
# =====================================================================


def _compute_letter_warnings_for_saved_text(text: str, vacancy_desc: str, profile: ProfileConfig) -> list[str]:
    warns: list[str] = []
    for ph in detect_letter_placeholders(text):
        warns.append(f"Незаполненная заглушка в письме: {ph}")
    for bad_addr, reason in detect_invalid_emails(text, profile=profile, vacancy_description=vacancy_desc):
        warns.append(f"Проверь email «{bad_addr}»: {reason}")
    for bp in detect_excluded_projects(text, profile):
        warns.append(f"В письме упомянут запрещённый проект из бан-листа: «{bp}»")
    for oc in detect_language_overclaims(text, profile):
        warns.append(oc)
    return warns


def learn_from_letter_diff(
    db: VacancyDB,
    profile: ProfileConfig,
    router: LLMRouter | None,
    *,
    vacancy: dict[str, Any],
    golden_letter: str,
    max_active_rules: int = MAX_ACTIVE_LEARNING_RULES,
    on_rules_changed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Сохраняет эталонное письмо пользователя, сравнивает с черновиком бота и извлекает 1–2 системных правила."""
    clean_golden = str(golden_letter or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(clean_golden) < 20:
        raise ValueError("Текст эталонного письма слишком короткий (минимум 20 символов).")

    vid_raw = vacancy.get("id")
    vid = int(vid_raw) if (vid_raw is not None and str(vid_raw).isdigit()) else None
    title = str(vacancy.get("title") or "").strip()
    company = str(vacancy.get("company") or "").strip()
    source = str(vacancy.get("source") or "").strip()
    description = str(vacancy.get("description") or "").strip()
    summary = str(vacancy.get("summary") or "").strip()

    # Достаём исходный черновик бота до перезаписи письма
    orig_draft = str(vacancy.get("original_cover_letter") or "").strip()
    current_cover = str(vacancy.get("cover_letter") or "").strip()
    if not orig_draft and current_cover and current_cover != clean_golden:
        orig_draft = current_cover

    if vid is not None:
        warns = _compute_letter_warnings_for_saved_text(clean_golden, description, profile)
        updated_vac = db.set_vacancy_cover_letter(
            vid,
            clean_golden,
            letter_warnings=warns,
            is_bot_draft=False,
            original_cover_letter=orig_draft if orig_draft else None,
        )
        if updated_vac and not orig_draft:
            orig_draft = str(updated_vac.get("original_cover_letter") or "").strip()

    keywords_text = extract_vacancy_keywords_text(title, company, description, summary)

    learned_summary = "Эталонное письмо сохранено и будет использоваться как пример стиля в похожих вакансиях."
    diff_res: dict[str, Any] = {
        "rules_added": [],
        "rules_updated": [],
        "rules_disabled_count": 0,
        "active_rules": db.list_learning_rules(profile.id, enabled_only=True, limit=50),
    }

    if router is not None and router.is_available:
        current_rules = db.list_learning_rules(profile.id, enabled_only=True, limit=50)
        has_meaningful_diff = bool(orig_draft and orig_draft.strip() != clean_golden.strip())

        sys_prompt = (
            "Ты — редактор-аналитик системы самообучения сопроводительных писем.\n"
            "Сравни исходный черновик бота (`original_draft`) и финальное эталонное письмо пользователя/наставника (`golden_letter`) "
            "на реальную вакансию. Выдели 1–2 КОНКРЕТНЫХ ПЕРЕИСПОЛЬЗУЕМЫХ УРОКА (правила `scope='letter'`), чему бот должен научиться.\n\n"
            "Верни СТРОГО валидный JSON-объект:\n"
            "{\n"
            '  "summary": "короткая живая выжимка (1 предложение до 180 символов), чему бот научился на этом письме",\n'
            '  "operations": [\n'
            "    {\n"
            '      "action": "add | update | disable",\n'
            '      "rule_id": null,\n'
            '      "scope": "letter",\n'
            '      "rule_text": "чёткое системное правило для будущих писем (1 предложение)",\n'
            '      "duplicate_of_id": null\n'
            "    }\n"
            "  ]\n"
            "}\n\n"
            "ПРАВИЛА ВЫВЕДЕНИЯ УРОКОВ:\n"
            "1. ЗАПРЕЩЕНО привязывать правило к конкретной компании из этой вакансии! Выводи системный урок про тон, честность формулировок "
            "(например, как подавать язык/ИИ-стек без завышения), структуру абзацев, подбор проектов, компактность контактов или ответы по чек-листу.\n"
            "2. Выводи максимум 1–2 самых важных правила (`scope='letter'`). Если похожее правило уже есть в `learning_rules` — используй `update` с его `rule_id`, НЕ создавай дубли!\n"
            f"3. Держи общее число активных правил <= {max_active_rules}. ЗАПРЕЩЕНО отключать (`disable`) правила с `origin=manual`, если они не полный дубль."
        )
        draft_block = (
            f"ИСХОДНЫЙ ЧЕРНОВИК БОТА (original_draft):\n{orig_draft[:3500]}"
            if has_meaningful_diff
            else "ИСХОДНЫЙ ЧЕРНОВИК БОТА: (отсутствовал или совпадает — проанализируй сильные приёмы стиля и честной подачи из эталонного письма)"
        )
        user_prompt = (
            f"ВАКАНСИЯ: {title} | Компания: {company}\n"
            f"Краткое описание вакансии:\n{description[:2000]}\n\n"
            f"ТЕКУЩИЕ АКТИВНЫЕ ПРАВИЛА ОБУЧЕНИЯ:\n{_format_existing_rules_for_llm(current_rules)}\n\n"
            f"{draft_block}\n\n"
            f"ЭТАЛОННОЕ ПИСЬМО ПОЛЬЗОВАТЕЛЯ (golden_letter):\n{clean_golden[:3500]}"
        )

        p2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
        parsed, _ = p2_router.complete_structured(sys_prompt, user_prompt, ConsolidationLLMResponse)
        if parsed.summary.strip():
            learned_summary = parsed.summary.strip()[:500]
        diff_res = _apply_rule_diff_operations(
            db,
            profile.id,
            parsed.operations,
            origin="letter_diff",
            source_vacancy_id=vid,
            max_active=max_active_rules,
        )
        if on_rules_changed is not None and (diff_res["rules_added"] or diff_res["rules_updated"]):
            try:
                on_rules_changed()
            except Exception as sync_exc:
                logger.warning("Не удалось синхронизировать YAML после обучения на письме: %s", sync_exc)

    saved_example = db.save_letter_example(
        profile.id,
        vacancy_id=vid,
        vacancy_title=title,
        company=company,
        source=source,
        keywords_text=keywords_text,
        original_draft=orig_draft,
        golden_letter=clean_golden,
        learned_summary=learned_summary,
    )

    return {
        "saved_example_id": int(saved_example["id"]),
        "example": saved_example,
        "learned_summary": learned_summary,
        "rules_added": diff_res["rules_added"],
        "rules_updated": diff_res["rules_updated"],
        "rules_disabled_count": diff_res["rules_disabled_count"],
        "active_rules": diff_res["active_rules"],
    }


# =====================================================================
# КОНТУР 3: Импорт «Разбора ошибок от умного AI» (Mentor Critique)
# =====================================================================


def ingest_critique(
    db: VacancyDB,
    profile: ProfileConfig,
    router: LLMRouter | None,
    *,
    critique_text: str,
    vacancy: dict[str, Any] | None = None,
    max_active_rules: int = MAX_ACTIVE_LEARNING_RULES,
    on_rules_changed: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Разбирает многострочную критику от внешнего AI/пользователя на атомарные правила по scope без дублей (<= 15)."""
    clean_critique = str(critique_text or "").strip()
    if len(clean_critique) < 10:
        raise ValueError("Текст разбора слишком короткий (вставьте замечания или список ошибок).")
    if router is None or not router.is_available:
        raise RuntimeError("Нет доступного LLM-провайдера для разбора и консолидации правил.")

    current_rules = db.list_learning_rules(profile.id, enabled_only=True, limit=50)
    vid: int | None = None
    vac_context = ""
    if isinstance(vacancy, dict) and vacancy:
        raw_vid = vacancy.get("id")
        if raw_vid is not None and str(raw_vid).isdigit():
            vid = int(raw_vid)
        vac_context = (
            "КОНТЕКСТ КАРТОЧКИ ВАКАНСИИ (на которой сделан разбор):\n"
            f"- Вакансия: {vacancy.get('title') or '—'} | Компания: {vacancy.get('company') or '—'}\n"
            f"- Балл бота: {vacancy.get('score') or 0}\n"
            f"- Выжимка: {str(vacancy.get('summary') or '')[:250]}\n"
            f"- Пробелы/флаги: {str(vacancy.get('cons') or '')[:220]} | {str(vacancy.get('red_flags') or '')[:220]}\n\n"
        )

    sys_prompt = (
        "Ты — архитектор базы знаний и правил самообучения AI Job Radar.\n"
        "Пользователь вставил разбор ошибок скоринга, аудита или сопроводительного письма (например, от старшего AI-наставника).\n"
        "Твоя задача — извлечь из этого текста чёткие, переиспользуемые системные правила, распределить их строго по `scope` "
        "и аккуратно объединить с уже существующими `learning_rules` без дублирования.\n\n"
        "Верни СТРОГО валидный JSON-объект:\n"
        "{\n"
        '  "summary": "краткий отчёт в 1-2 предложения на русском: сколько правил усвоено/объединено и в каких контурах",\n'
        '  "operations": [\n'
        "    {\n"
        '      "action": "add | update | disable",\n'
        '      "rule_id": null,\n'
        '      "scope": "scoring | audit | letter | all",\n'
        '      "rule_text": "чёткое ёмкое правило в 1-2 предложения без воды",\n'
        '      "duplicate_of_id": null\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "ПРАВИЛА НАЗНАЧЕНИЯ `scope` И ДЕДУПЛИКАЦИИ:\n"
        "- `scoring`: как считать балл, какие роли/грейды/языки штрафовать, за что не завышать оценку.\n"
        "- `audit`: как проверять работодателя, красные флаги, честную сверку `honest_fit` и не выдумывать требования.\n"
        "- `letter`: тон, честность, контакты, запрещённые проекты/слова, структура и чек-лист сопроводительного письма.\n"
        "- `all`: сквозные правила (например, языковые ограничения или запрет галлюцинаций во всех блоках).\n"
        "- Обобщай названия конкретных компаний из примера в общий класс ситуаций, но сохраняй конкретные запреты кандидата.\n"
        "- Если смысл пункта уже есть в текущих правилах — делай `update` существующего `rule_id`, НЕ плоди дубли!\n"
        f"- Удерживай пул активных правил компактным (<= {max_active_rules}). ЗАПРЕЩЕНО делать `disable` правилам с `origin=manual`, если они не полный дубль."
    )
    user_prompt = (
        f"ПРОФИЛЬ КАНДИДАТА: {profile.name}\n\n"
        f"{vac_context}"
        f"ТЕКУЩИЕ АКТИВНЫЕ ПРАВИЛА ОБУЧЕНИЯ ({len(current_rules)} шт.):\n"
        f"{_format_existing_rules_for_llm(current_rules)}\n\n"
        f"ВХОДНОЙ РАЗБОР ОШИБОК / КРИТИКА ОТ НАСТАВНИКА:\n{clean_critique[:8000]}"
    )

    p2_router = router.for_phase2() if hasattr(router, "for_phase2") else router
    parsed, _ = p2_router.complete_structured(sys_prompt, user_prompt, ConsolidationLLMResponse)

    diff_res = _apply_rule_diff_operations(
        db,
        profile.id,
        parsed.operations,
        origin="mentor_critique",
        source_vacancy_id=vid,
        max_active=max_active_rules,
    )
    if on_rules_changed is not None and (diff_res["rules_added"] or diff_res["rules_updated"]):
        try:
            on_rules_changed()
        except Exception as sync_exc:
            logger.warning("Не удалось синхронизировать YAML после импорта разбора: %s", sync_exc)

    return {
        "summary": (parsed.summary or "Разбор ошибок усвоен и объединён с базой правил.").strip(),
        "rules_added": diff_res["rules_added"],
        "rules_updated": diff_res["rules_updated"],
        "rules_disabled_count": diff_res["rules_disabled_count"],
        "active_rules": diff_res["active_rules"],
    }


ingest_mentor_critique = ingest_critique
