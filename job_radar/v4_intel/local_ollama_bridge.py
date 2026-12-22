"""Локальный мост к Ollama на чистом stdlib (`urllib.request`) как бесплатный офлайн-резерв LLM."""

from __future__ import annotations

import http.client
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024

# Приоритет семейств текстовых моделей строго по контракту
_FAMILY_PRIORITY: tuple[tuple[int, re.Pattern[str]], ...] = (
    (0, re.compile(r"(?:^|[/_\-\s])qwen3(?:[:.\-_\s]|$)", re.IGNORECASE)),
    (1, re.compile(r"(?:^|[/_\-\s])qwen2\.5(?:[:.\-_\s]|$)", re.IGNORECASE)),
    (2, re.compile(r"(?:^|[/_\-\s])deepseek", re.IGNORECASE)),
    (3, re.compile(r"(?:^|[/_\-\s])(?:chat)?glm(?:[\d.\-_:]|$)", re.IGNORECASE)),
    (4, re.compile(r"(?:^|[/_\-\s])llama[\-_]?3", re.IGNORECASE)),
    (5, re.compile(r"(?:^|[/_\-\s])(?:mistral|mixtral)", re.IGNORECASE)),
)

# Не-чат модели (embedding, reranker, аудио, изображения, модерация)
_EXCLUDED_MODEL_TOKENS: tuple[str, ...] = (
    "embed",
    "embedding",
    "bge-",
    "bge:",
    "bge_",
    "gte-",
    "all-minilm",
    "minilm",
    "paraphrase-multilingual",
    "rerank",
    "e5-",
    "snowflake-arctic-embed",
    "nomic-embed",
    "mxbai-embed",
    "whisper",
    "tts",
    "kokoro",
    "piper",
    "flux",
    "sdxl",
    "ocr",
    "guard",
    "clip",
    "siglip",
)

_SPECIALIZED_PENALTY_TOKENS: tuple[str, ...] = (
    "coder",
    "math",
    "-vl",
    "_vl",
    "vision",
    "llava",
    "bakllava",
    "moondream",
)

_EMBED_ONLY_FAMILIES: frozenset[str] = frozenset(
    {"bert", "nomic-bert", "clip", "xlm-roberta", "roberta", "mpnet"}
)

_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$")
_HOST_PORT_RE = re.compile(r"^[a-zA-Z0-9._\-]+:\d+(?:/.*)?$")
_PARAM_SIZE_RE = re.compile(r"(?:^|[:\-_/\s])(\d+(?:\.\d+)?)\s*([bm])(?:\b|[\-_:]|$)", re.IGNORECASE)
_PAIRED_THINK_RE = re.compile(
    r"<(think|thought|reasoning)\b[^>]*>[\s\S]*?</\1\s*>",
    re.IGNORECASE,
)
_CLOSING_THINK_RE = re.compile(r"</(?:think|thought|reasoning)\s*>", re.IGNORECASE)
_OPENING_THINK_RE = re.compile(r"<(?:think|thought|reasoning)\b[^>]*>[\s\S]*$", re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def _safe_timeout(value: Any, default: float, *, min_val: float = 0.05, max_val: float = 300.0) -> float:
    """Валидирует таймаут, защищаясь от None, bool, NaN и inf."""
    if value is None or isinstance(value, bool):
        return default
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(f):
        return default
    return max(min_val, min(max_val, f))


def _normalize_base_url(base_url: str | None) -> str:
    """Нормализует базовый URL Ollama, срезая /v1 и /api, и строго валидирует http/https, хост и порт."""
    if base_url is not None and not isinstance(base_url, str):
        raise ValueError(f"Недопустимый тип base_url: {type(base_url).__name__}")

    raw = (base_url or "").strip()
    if not raw:
        raw = DEFAULT_OLLAMA_BASE_URL

    if "://" not in raw:
        m_scheme = _SCHEME_PREFIX_RE.match(raw)
        if m_scheme and not _HOST_PORT_RE.match(raw):
            raise ValueError(f"Недопустимая схема URL Ollama: {base_url!r}")
        raw = f"http://{raw}"

    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Недопустимый URL Ollama: {base_url!r}")

    # Явно валидируем порт (диапазон 1..65535 и отсутствие мусора)
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Недопустимый порт в URL Ollama: {base_url!r}")

    host_clean = parsed.hostname.strip()
    if host_clean.lower() == "localhost":
        host_clean = "127.0.0.1"
    elif ":" in host_clean and not host_clean.startswith("["):
        host_clean = f"[{host_clean}]"
    netloc_clean = f"{host_clean}:{port}" if port is not None else host_clean

    path = parsed.path.rstrip("/")
    for suffix in (
        "/v1/chat/completions",
        "/api/chat",
        "/api/generate",
        "/api/tags",
        "/v1",
        "/api",
    ):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break

    return urllib.parse.urlunsplit((parsed.scheme.lower(), netloc_clean, path, "", ""))


def _is_loopback_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _http_open(request: urllib.request.Request, timeout: float) -> Any:
    """Открывает HTTP-запрос; для loopback обходит системные прокси, если они заданы."""
    if _is_loopback_url(request.full_url) and urllib.request.getproxies():
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout)


def _is_non_chat_model(name: str, details: dict[str, Any] | None = None) -> bool:
    """Отсеивает embedding, rerank, аудио и прочие нетекстовые модели."""
    low = name.strip().lower()
    if not low:
        return True
    if any(tok in low for tok in _EXCLUDED_MODEL_TOKENS):
        return True
    if isinstance(details, dict):
        raw_families = details.get("families")
        if isinstance(raw_families, list) and raw_families:
            norm_fams = {str(f or "").strip().lower() for f in raw_families if str(f or "").strip()}
            if norm_fams and norm_fams.issubset(_EMBED_ONLY_FAMILIES):
                return True
        fam = str(details.get("family") or "").strip().lower()
        if fam in _EMBED_ONLY_FAMILIES:
            return True
    return False


def _extract_param_size_b(name: str, item: dict[str, Any]) -> float | None:
    """Извлекает приблизительный размер модели в миллиардах параметров."""
    details = item.get("details") if isinstance(item.get("details"), dict) else {}
    raw_ps = str(details.get("parameter_size") or "").strip()
    if raw_ps:
        m = re.search(r"(\d+(?:\.\d+)?)\s*([bm])", raw_ps, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            return val / 1000.0 if m.group(2).lower() == "m" else val

    m_name = _PARAM_SIZE_RE.search(name)
    if m_name:
        val = float(m_name.group(1))
        return val / 1000.0 if m_name.group(2).lower() == "m" else val

    raw_bytes = item.get("size")
    if (
        isinstance(raw_bytes, (int, float))
        and not isinstance(raw_bytes, bool)
        and math.isfinite(raw_bytes)
        and raw_bytes > 0
    ):
        gb = float(raw_bytes) / (1024.0**3)
        return round(gb / 0.65, 2)
    return None


def _model_sort_key(name: str, item: dict[str, Any]) -> tuple[int, int, int, float, str]:
    """Ключ сортировки чат-моделей: строгий приоритет семейств, затем баланс размера 7B..16B."""
    low = name.strip().lower()
    family_rank = 6
    for rank, pat in _FAMILY_PRIORITY:
        if pat.search(low):
            family_rank = rank
            break

    spec_penalty = 1 if any(tok in low for tok in _SPECIALIZED_PENALTY_TOKENS) else 0
    params_b = _extract_param_size_b(name, item)

    if params_b is None:
        size_tier = 1
        size_tie = 0.0
    elif 7.0 <= params_b <= 16.5:
        size_tier = 0
        size_tie = -params_b
    elif 16.5 < params_b <= 35.0:
        size_tier = 1
        size_tie = params_b
    elif 3.0 <= params_b < 7.0:
        size_tier = 2
        size_tie = -params_b
    elif params_b > 35.0:
        size_tier = 3
        size_tie = params_b
    else:
        size_tier = 4
        size_tie = -params_b

    return (family_rank, spec_penalty, size_tier, size_tie, low)


def _extract_first_valid_json(text: str) -> str | None:
    """Извлекает первый валидный JSON-объект или массив из текста с помощью JSONDecoder.raw_decode."""
    decoder = json.JSONDecoder()
    n = len(text)
    pos = 0
    while pos < n:
        idx_obj = text.find("{", pos)
        idx_arr = text.find("[", pos)
        if idx_obj == -1 and idx_arr == -1:
            return None
        if idx_obj == -1:
            idx = idx_arr
        elif idx_arr == -1:
            idx = idx_obj
        else:
            idx = idx_obj if idx_obj < idx_arr else idx_arr
        try:
            obj, end_idx = decoder.raw_decode(text, idx)
            if isinstance(obj, (dict, list)):
                return text[idx:end_idx].strip()
        except json.JSONDecodeError:
            pass
        pos = idx + 1
    return None


def strip_think_blocks(text: str | None, *, json_mode: bool = False) -> str:
    """Очищает блоки рассуждений (<think>...</think> и аналоги) и при json_mode извлекает чистый JSON."""
    cleaned = str(text or "")
    if not cleaned.strip():
        return ""

    # 1. Удаляем все парные теги <think>...</think>, <thought>...</thought>, <reasoning>...</reasoning>
    cleaned = _PAIRED_THINK_RE.sub("", cleaned)

    # 2. Если остался висячий закрывающий </think> (артефакт DeepSeek-R1), берём хвост после последнего
    closing_matches = list(_CLOSING_THINK_RE.finditer(cleaned))
    if closing_matches:
        cleaned = cleaned[closing_matches[-1].end() :]

    # 3. Если остался незакрытый <think> (обрыв генерации), удаляем всё от него до конца
    cleaned = _OPENING_THINK_RE.sub("", cleaned)
    cleaned = cleaned.strip()

    if not json_mode or not cleaned:
        return cleaned

    # 4. Сначала ищем валидный JSON в markdown-блоках ```json ... ```
    for fence_m in _JSON_FENCE_RE.finditer(cleaned):
        candidate = fence_m.group(1).strip()
        extracted = _extract_first_valid_json(candidate)
        if extracted is not None:
            return extracted

    # 5. Иначе извлекаем первый валидный dict/list прямо из текста (отсекая префиксы и хвосты)
    extracted = _extract_first_valid_json(cleaned)
    return extracted if extracted is not None else cleaned


def probe_local_ollama(
    base_url: str | None = DEFAULT_OLLAMA_BASE_URL,
    timeout: float = 1.2,
) -> dict[str, Any]:
    """Безопасно опрашивает `/api/tags` локальной Ollama и выбирает лучшую текстовую модель.

    Никогда не бросает необработанных исключений.
    """
    unavailable: dict[str, Any] = {
        "available": False,
        "models": [],
        "recommended_model": None,
    }
    try:
        root_url = _normalize_base_url(base_url)
        req = urllib.request.Request(
            url=f"{root_url}/api/tags",
            headers={"Accept": "application/json"},
            method="GET",
        )
        safe_timeout = _safe_timeout(timeout, default=1.2, min_val=0.05, max_val=30.0)
        with _http_open(req, timeout=safe_timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            if status != 200:
                return unavailable
            raw_bytes = resp.read(_MAX_RESPONSE_BYTES)
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return unavailable

    if not isinstance(payload, dict):
        return unavailable
    raw_models = payload.get("models")
    if not isinstance(raw_models, list):
        return unavailable

    seen: set[str] = set()
    scored_models: list[tuple[tuple[int, int, int, float, str], str]] = []
    for item in raw_models:
        if isinstance(item, str):
            item_dict: dict[str, Any] = {"name": item}
        elif isinstance(item, dict):
            item_dict = item
        else:
            continue
        raw_name = item_dict.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raw_name = item_dict.get("model")
        if not isinstance(raw_name, str):
            continue
        name = raw_name.strip()
        if not name:
            continue
        low = name.lower()
        if low in seen:
            continue
        seen.add(low)
        details = item_dict.get("details") if isinstance(item_dict.get("details"), dict) else None
        if _is_non_chat_model(name, details):
            continue
        scored_models.append((_model_sort_key(name, item_dict), name))

    scored_models.sort(key=lambda pair: pair[0])
    models = [name for _, name in scored_models]
    recommended = models[0] if models else None
    return {
        "available": True,
        "models": models,
        "recommended_model": recommended,
    }


def call_local_ollama(
    prompt: str,
    system_prompt: str = "",
    model: str | None = None,
    base_url: str | None = DEFAULT_OLLAMA_BASE_URL,
    timeout: float = 45.0,
    json_mode: bool = False,
) -> str:
    """Отправляет запрос в `/api/chat` локальной Ollama (`stream: False`) и очищает `<think>`-блоки."""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Параметр prompt не может быть пустым.")

    root_url = _normalize_base_url(base_url)
    safe_timeout = _safe_timeout(timeout, default=45.0, min_val=0.1, max_val=300.0)

    resolved_model = str(model or "").strip()
    if not resolved_model:
        probe = probe_local_ollama(base_url=root_url, timeout=min(safe_timeout, 2.0))
        if not probe.get("available") or not probe.get("recommended_model"):
            raise RuntimeError("Локальная Ollama недоступна или не содержит подходящих текстовых моделей.")
        resolved_model = str(probe["recommended_model"])

    messages: list[dict[str, str]] = []
    clean_sys = str(system_prompt or "").strip()
    if clean_sys:
        messages.append({"role": "system", "content": clean_sys})
    messages.append({"role": "user", "content": clean_prompt})

    body: dict[str, Any] = {
        "model": resolved_model,
        "messages": messages,
        "stream": False,
    }
    if json_mode:
        body["format"] = "json"

    req = urllib.request.Request(
        url=f"{root_url}/api/chat",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with _http_open(req, timeout=safe_timeout) as resp:
            raw_bytes = resp.read(_MAX_RESPONSE_BYTES)
    except urllib.error.HTTPError as exc:
        err_detail = ""
        try:
            err_body = exc.read(512).decode("utf-8", errors="replace").strip()
            if err_body:
                try:
                    err_json = json.loads(err_body)
                    if isinstance(err_json, dict) and err_json.get("error"):
                        err_detail = str(err_json["error"]).strip()
                    else:
                        err_detail = err_body[:240]
                except Exception:
                    err_detail = err_body[:240]
        except Exception:
            err_detail = str(exc.reason or "")
        raise RuntimeError(f"Ollama HTTP {exc.code}: {err_detail or exc.reason}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"Ошибка соединения с локальной Ollama ({root_url}): {exc}") from exc

    try:
        payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Ollama вернула некорректный JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError("Ollama вернула неожиданный формат ответа (не JSON-объект).")
    if payload.get("error"):
        raise RuntimeError(f"Ошибка Ollama: {payload['error']}")

    msg = payload.get("message")
    raw_content = ""
    raw_thinking = ""
    if isinstance(msg, dict):
        raw_content = str(msg.get("content") or "")
        raw_thinking = str(msg.get("thinking") or "")
    elif isinstance(payload.get("response"), str):
        raw_content = payload["response"]

    cleaned = strip_think_blocks(raw_content, json_mode=json_mode)
    if not cleaned and (raw_thinking.strip() or raw_content.strip()):
        raise RuntimeError("Ollama вернула пустой итоговый ответ (весь вывод ушёл в блок рассуждений).")
    return cleaned
