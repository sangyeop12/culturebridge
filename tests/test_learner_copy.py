from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from culturebridge.config import get_settings
from culturebridge.database import initialize_database, transaction
from culturebridge.domain.learning import LearningConversation
from culturebridge.domain.models import CollectedSource, ExtractedField, LearningLevel
from culturebridge.main import app
from culturebridge.services.comparison_service import create_saved_comparison, get_saved_comparison
from culturebridge.ui.learner_copy import (
    comparable_points,
    comparison_note,
    error_notice,
    recommendation_note,
    source_scope,
)

INTERNAL = "INTERNAL_DIAGNOSTIC_target_tool_검사전용"


def test_incomplete_categories_are_hidden_without_mutating_saved_result(saved):
    result = saved.comparison
    before = result.model_dump_json()
    assert [p.category for p in comparable_points(result)] == ["재료"]
    assert result.model_dump_json() == before
    result.extracted_fields = []
    assert comparable_points(result) == []


def test_generic_comparison_has_no_missing_category_notice(saved):
    with TestClient(app) as client:
        response = client.get(f"/compare/seokguram/horyuji?saved_id={saved.id}")
    assert "이 항목은 자료가 더 필요해요" not in response.text
    assert "요청한 시대" not in response.text


@pytest.mark.parametrize("level", ["beginner", "intermediate", "advanced"])
def test_missing_evidence_cards_are_hidden_in_saved_details(saved, level):
    from culturebridge.services.display_service import display_name

    missing = ExtractedField(
        heritage_id="horyuji", category="종교적 배경", note="없는 항목은 표시하지 않는다."
    )
    saved.comparison.level = LearningLevel(level)
    saved.comparison.extracted_fields.append(missing)
    with transaction() as connection:
        connection.execute(
            "UPDATE comparisons SET content_json=? WHERE id=?",
            (saved.model_dump_json(), saved.id),
        )
    before = get_saved_comparison(saved.id).model_dump_json()
    with TestClient(app) as client:
        response = client.get(f"/compare/seokguram/horyuji?saved_id={saved.id}&level={level}")
    assert response.status_code == 200
    assert "아직 설명할 자료가 충분하지 않아요" not in response.text
    assert "공식 설명에서 이 특징을 찾지 못했어요" not in response.text
    assert "현재 공식 자료에서 이 항목의 직접 근거를 찾지 못했어요" not in response.text
    assert display_name("horyuji", "호류지") + " · 종교적 배경" not in response.text
    assert "화강암으로 만든 건물이다." in response.text
    assert get_saved_comparison(saved.id).model_dump_json() == before


def test_report_uses_same_complete_categories_as_comparison(saved):
    from culturebridge.services.learning_report_service import learning_report

    report = learning_report(saved.id)
    assert [row["category"] for row in report["comparison"]] == ["재료"]
    assert INTERNAL not in str(report["comparison"])
    assert "학습용 검토 후보" not in str(report["notices"])


def test_readings_prepare_only_shared_evidence_and_stop_on_quota(saved, monkeypatch):
    from culturebridge.services import korean_lesson_service as korean
    from culturebridge.services.evidence_comparison_service import shared_fields

    comparison = saved.comparison
    for source in comparison.collected_sources:
        source.content = "The building is made of wood."
    for field in comparison.extracted_fields:
        field.value = field.evidence_quote = "The building is made of wood."
    assert len(shared_fields(comparison)) == 2
    calls = []

    def translate(source, level, **kwargs):
        calls.append(source.id)
        raise korean.KoreanQuotaError("quota")

    monkeypatch.setattr(korean, "korean_lesson", translate)
    with pytest.raises(korean.KoreanQuotaError):
        korean.prepare_comparison_readings(comparison)
    assert len(calls) == 1


def test_comparison_prepares_readings_after_saving_and_survives_quota(saved, monkeypatch):
    from culturebridge.services import korean_lesson_service as korean

    prepared = []

    def prepare(result):
        assert get_saved_comparison(result.saved_id).comparison.saved_id == result.saved_id
        prepared.append(result.saved_id)
        raise korean.KoreanQuotaError("quota")

    monkeypatch.setattr(korean, "prepare_comparison_readings", prepare)
    result = create_saved_comparison(
        "seokguram",
        "horyuji",
        LearningLevel.BEGINNER,
        collected_sources=saved.comparison.collected_sources,
        extracted_fields=saved.comparison.extracted_fields,
    )
    assert prepared == [result.saved_id]
    assert get_saved_comparison(result.saved_id).comparison.saved_id == result.saved_id


@pytest.fixture
def saved(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "db_path", tmp_path / "presentation.db")
    monkeypatch.setattr(get_settings(), "gemini_enabled", False)
    initialize_database()
    sources, fields = [], []
    for identity, quote in [
        ("seokguram", "화강암으로 만든 건물이다."),
        ("horyuji", "목재로 만든 건물이다."),
    ]:
        source = CollectedSource(
            id=identity + "-source",
            heritage_id=identity,
            title="공식 자료",
            organization="공식 기관",
            source_url="https://www.khs.go.kr/",
            feed_url="https://www.khs.go.kr/",
            retrieved_at=datetime.now(UTC),
            content=quote,
            status="cached",
            content_kind="individual_text",
            scope_note=INTERNAL,
        )
        sources.append(source)
        fields.append(
            ExtractedField(
                heritage_id=identity,
                category="재료",
                value=quote,
                source_id=source.id,
                source_url=source.source_url,
                evidence_quote=quote,
                verification_status="needs_review",
                note=INTERNAL,
            )
        )
    result = create_saved_comparison(
        "seokguram",
        "horyuji",
        LearningLevel.BEGINNER,
        collected_sources=sources,
        extracted_fields=fields,
    )
    record = get_saved_comparison(result.saved_id)
    record.comparison.verification_note = INTERNAL
    for point in record.comparison.differences:
        point.explanation = INTERNAL
    for common in record.comparison.common_evidence:
        common.context_note = INTERNAL
    for source in record.sources:
        source.scope_note = INTERNAL
    with transaction() as connection:
        connection.execute(
            "UPDATE comparisons SET content_json=? WHERE id=?",
            (record.model_dump_json(), result.saved_id),
        )
    return record


def test_saved_page_does_not_render_internal_notes_or_change_records(saved):
    before = get_saved_comparison(saved.id).model_dump_json()
    with TestClient(app) as client:
        response = client.get(f"/compare/seokguram/horyuji?saved_id={saved.id}")
    assert response.status_code == 200
    assert INTERNAL not in response.text
    assert "화강암으로 만든 건물이다." in response.text
    assert "목재로 만든 건물이다." in response.text
    assert "공식 원문" in response.text
    assert get_saved_comparison(saved.id).model_dump_json() == before


def test_comparison_uses_evidence_not_stored_explanation(saved):
    result = saved.comparison
    point = next(p for p in result.differences if p.category == "재료")
    text = comparison_note(result, point)
    assert INTERNAL not in text
    assert "화강암" in text and "나무" in text
    assert "왼쪽" not in text and "오른쪽" not in text
    assert "교류" not in text and "영향 관계" not in text


def test_missing_evidence_is_not_invented(saved):
    result = saved.comparison
    result.collected_sources[0].status = "stale"
    point = next(p for p in result.differences if p.category == "재료")
    assert "자료가 더 필요" in comparison_note(result, point)
    assert "화강암" not in comparison_note(result, point)


def test_raw_errors_and_source_notes_are_not_exposed(saved):
    assert INTERNAL not in error_notice(RuntimeError(INTERNAL))
    for source in saved.comparison.collected_sources:
        assert INTERNAL not in source_scope(source)
        assert "공식 자료" in source_scope(source)


def test_recommendation_keeps_learning_focus_without_raw_criteria():
    text = recommendation_note(["함께 확인할 수 있는 항목: 구조 · 재료", INTERNAL])
    assert "구조" in text and "재료" in text
    assert INTERNAL not in text


def test_chat_keeps_activity_but_hides_planner_rationale(saved, monkeypatch):
    from importlib import import_module

    chat = import_module("culturebridge.ui.learning_chat")
    state = LearningConversation(
        id=uuid4(),
        revision=0,
        tool_observations=[{"tool": "read", "status": "ok", "reason": INTERNAL}],
        plan_history=[{"reason": INTERNAL}],
    )
    monkeypatch.setattr(chat, "get_conversation", lambda _: state)
    before = state.model_dump_json()
    with TestClient(app) as client:
        response = client.get(f"/learn?conversation_id={state.id}")
    assert response.status_code == 200
    assert INTERNAL not in response.text
    assert "공식 근거 읽기" in response.text
    assert state.model_dump_json() == before


def test_learning_steps_keep_topics_without_review_jargon():
    from culturebridge.ui.learning_steps import step_label

    assert step_label("구조의 주장과 원문 범위 대조") == "구조 살펴보기 · 공식 설명 함께 읽기"
    assert "공통점 후보" not in step_label("공통점 후보의 양쪽 근거와 대체 해석 검토")
    assert step_label("무엇으로 만들었는지 보기") == "무엇으로 만들었는지 보기"
