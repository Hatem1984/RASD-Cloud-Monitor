"""The ministry section must resolve its real builder.

The builder module was deleted as a "dead engine" on 22 Dec while
daily_official_section still imported it. A bare except turned the
ModuleNotFoundError into a HOLD with no reason, so dailies went out without the
ministry section and nothing failed. These tests pin both halves: the module
resolves, and a held section names its reason in Arabic.
"""
import importlib

import scheduled_rasd


def test_default_builder_module_resolves():
    module = importlib.import_module("rasd_official_daily")
    assert callable(module.build_official_daily)


def test_section_module_points_at_the_builder_that_exists():
    section = importlib.import_module("daily_official_section")
    source = open(section.__file__, encoding="utf-8").read()
    assert "from rasd_official_daily import build_official_daily" in source


def test_missing_module_is_named_not_swallowed():
    code, arabic = scheduled_rasd.official_hold_reason(
        ModuleNotFoundError("No module named 'rasd_official_daily'"))
    assert code == "official_section_module_missing"
    assert arabic


def test_time_budget_hold_keeps_its_own_reason():
    code, arabic = scheduled_rasd.official_hold_reason(
        RuntimeError("official_time_budget_hold"))
    assert code == "official_time_budget_hold"
    assert arabic


def test_unknown_failure_still_gets_an_arabic_reason():
    code, arabic = scheduled_rasd.official_hold_reason(ValueError("official_receipt_invalid"))
    assert code == "official_section_error"
    assert arabic


def test_body_names_the_reason_when_the_section_is_held():
    note = scheduled_rasd.official_section_note(
        "HOLD_BASE_REPORT_PRESERVED", "مكوّن قسم الوزارة غير متوفر في هذه النسخة")
    assert "السبب: مكوّن قسم الوزارة غير متوفر في هذه النسخة" in note
    assert "حُفظ التقرير الصحفي الأساسي" in note


def test_each_section_state_keeps_its_own_sentence():
    assert "قسمًا مستقلًا" in scheduled_rasd.official_section_note("VERIFIED_FIRST_PAGE")
    assert "لم يثبت تطابق تاريخ" in scheduled_rasd.official_section_note(
        "NO_VERIFIED_DATE_MATCH_FIRST_PAGE")
    assert "معلق" in scheduled_rasd.official_section_note("HOLD")
    assert scheduled_rasd.official_section_note("NOT_ENABLED") == ""
