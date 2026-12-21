"""Тесты валидации конфигурации (Pydantic v2) и автомиграции legacy config.yaml (v1)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from job_radar.config_schema import (
    DeliveryConfig,
    ProfileConfig,
    is_legacy_v1_config,
    load_runtime_settings,
    migrate_legacy_config,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_load_example_v2_config(tmp_path: Path) -> None:
    settings = load_runtime_settings(
        config_path=PROJECT_ROOT / "config.example.yaml",
        base_dir=tmp_path,
    )
    assert not settings.is_legacy_migrated
    assert settings.config.version == 2
    assert len(settings.config.profiles) == 1
    prof = settings.config.profiles[0]
    assert prof.id == "example_specialist"
    assert prof.scoring.batch_size == 6
    assert "hh" in prof.sources.enabled


def test_migrate_legacy_v1_config_synthetic(tmp_path: Path) -> None:
    legacy_yaml = {
        "search": {
            "queries": ["Python developer", "n8n"],
            "tg_keywords": ["python", "n8n"],
            "stop_words": ["senior", "1с"],
            "remote_only": True,
            "max_per_source": 30,
        },
        "scoring": {
            "min_score": 65,
            "max_telegram_cards": 7,
            "max_ai_per_run": 25,
        },
        "sources": {
            "enabled": {"hh": True, "habr": False},
            "telegram_channels": ["@job_python", "bot_jobs"],
        },
        "profile": "Кандидат: разработчик Python.",
    }
    assert is_legacy_v1_config(legacy_yaml)
    migrated = migrate_legacy_config(legacy_yaml)
    assert migrated["version"] == 2
    assert migrated["delivery"]["max_telegram_cards"] == 7
    assert migrated["profiles"][0]["search"]["stop_words_title"] == ["senior", "1с"]

    cfg_path = tmp_path / "legacy_config.yaml"
    cfg_path.write_text(yaml.safe_dump(legacy_yaml, allow_unicode=True), encoding="utf-8")
    settings = load_runtime_settings(config_path=cfg_path, base_dir=tmp_path)
    assert settings.is_legacy_migrated
    assert settings.config.profiles[0].id == "default"
    assert settings.config.profiles[0].sources.telegram_channels == ["job_python", "bot_jobs"]


def test_migrate_original_repo_config_if_present(tmp_path: Path) -> None:
    orig_cfg = PROJECT_ROOT / "job-radar-main" / "config.yaml"
    if not orig_cfg.exists():
        pytest.skip("Эталонный job-radar-main/config.yaml отсутствует")
    settings = load_runtime_settings(config_path=orig_cfg, base_dir=tmp_path)
    assert settings.is_legacy_migrated
    assert len(settings.config.profiles) == 1
    assert len(settings.config.profiles[0].search.queries) >= 10
    assert settings.config.delivery.max_telegram_cards == 12


def test_invalid_quiet_hours_raises() -> None:
    with pytest.raises(ValueError):
        DeliveryConfig(quiet_hours=[23, 7, 10])
    with pytest.raises(ValueError):
        DeliveryConfig(quiet_hours=[25, 7])


def test_profile_custom_instructions_roundtrip_and_backward_compat(tmp_path: Path) -> None:
    # 1. Обратная совместимость: старый YAML без custom_instructions и с null
    legacy_prof_dict = {"id": "old_prof", "name": "Old Profile", "bio": "Python dev"}
    p_old = ProfileConfig.model_validate(legacy_prof_dict)
    assert p_old.custom_instructions == ""

    p_null = ProfileConfig.model_validate({"id": "null_prof", "custom_instructions": None})
    assert p_null.custom_instructions == ""

    # 2. Сериализация и обратная загрузка через YAML
    p_new = ProfileConfig(
        id="strict_track",
        name="Async Python",
        bio="Python automation",
        custom_instructions="  Убрать звонки и холодные продажи  ",
    )
    assert p_new.custom_instructions == "Убрать звонки и холодные продажи"

    prof_file = tmp_path / "strict_track.yaml"
    prof_file.write_text(
        yaml.safe_dump(p_new.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(
        yaml.safe_dump({"version": 2, "profile_files": ["strict_track.yaml"]}, allow_unicode=True),
        encoding="utf-8",
    )

    settings = load_runtime_settings(config_path=cfg_file, base_dir=tmp_path)
    assert settings.config.profiles[0].custom_instructions == "Убрать звонки и холодные продажи"
