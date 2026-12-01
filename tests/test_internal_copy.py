import copy

from fastapi.testclient import TestClient

from culturebridge.config import get_settings
from culturebridge.database import initialize_database
from culturebridge.services.learner_text_service import INTERNAL_SENTENCES, learner_text


def test_known_diagnostics_are_removed_from_generated_prose():
    for sentence in INTERNAL_SENTENCES:
        assert learner_text(sentence) == ""
        assert sentence not in learner_text("배운 내용을 정리해요. " + sentence)


def test_embedded_official_quotes_remain_verbatim():
    quote = "추출의 역사적 의미는 추가 검토가 필요합니다."
    result = learner_text(quote + " · " + quote, quotes=[quote])
    assert result.count(quote) == 2
    historical = "이 건물은 751년에 세운 것으로 추정되며, 현재의 건물은 재건되었다."
    assert learner_text(historical) == historical


def test_official_dictionary_entry_is_not_filtered_as_generated_prose():
    from culturebridge.domain.learning import ConversationMessage
    from culturebridge.services.learning_preferences import LearningPreferences
    from culturebridge.ui.learning_chat import message_body

    text = "뜻풀이  원문: 추출의 역사적 의미는 추가 검토가 필요합니다."
    message = ConversationMessage(role="assistant", kind="dictionary", text=text)
    assert message_body(message, LearningPreferences()) == text


def test_legacy_review_keeps_quote_and_learning_activity():
    quote = "The hall was rebuilt in 1644."
    text = (
        "복습 항목: 시대 · 원문: " + quote + " · 해당 자료의 설명을 고르는 문제입니다. "
        "추출의 역사적 의미는 추가 검토가 필요합니다. "
        "보충 활동: 건립과 재건을 구분해 보세요."
    )
    cleaned = learner_text(text)
    assert quote in cleaned and "건립과 재건을 구분해 보세요." in cleaned
    assert "추출의 역사적" not in cleaned


def test_history_renders_old_copy_without_rewriting_saved_record(tmp_path, monkeypatch):
    from culturebridge.main import app
    from culturebridge.ui import pages

    monkeypatch.setattr(get_settings(), "db_path", tmp_path / "copy.db")
    initialize_database()
    old = {
        "id": 1,
        "heritage_id": "seokguram",
        "heritage_name": "석굴암",
        "comparison_id": None,
        "level": "beginner",
        "score": 2,
        "total": 5,
        "created_at": "2026-10-14 12:00:00",
        "can_conversation_review": False,
        "result": {
            "review_steps": [
                "원문: The hall has a wooden roof. · "
                "추출의 역사적 의미는 추가 검토가 필요합니다. 보충 활동: 재료를 찾아보세요."
            ]
        },
    }
    before = copy.deepcopy(old)
    monkeypatch.setattr(pages, "list_learning_reviews", lambda **kwargs: [old])
    with TestClient(app) as client:
        response = client.get("/learning-history")
    assert response.status_code == 200
    assert "추출의 역사적 의미" not in response.text
    assert "The hall has a wooden roof." in response.text
    assert "재료를 찾아보세요." in response.text
    assert old == before
