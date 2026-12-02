import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from culturebridge.config import get_settings
from culturebridge.database import initialize_database, transaction
from culturebridge.domain.learning import (
    ConversationMessage,
    LearningConversation,
    LearningDecision,
)
from culturebridge.services.learning_goal_service import (
    learning_goal_view,
    update_learning_objective,
    usable_objective,
)
from culturebridge.services.learning_outcome_service import update_contract


def conversation():
    return LearningConversation(id=uuid4(), revision=0)


def test_ai_objective_is_saved_separately_from_steps_and_not_mastery():
    state = conversation()
    objective = "미륵사지 석탑의 구조적 특징을 찾아 내 말로 설명해요."
    decision = LearningDecision(action="explain", objective=objective, plan=["read", "explain"])
    update_learning_objective(state, decision, ai_planned=True)
    assert state.learning_objective == objective and state.objective_origin == "ai"
    assert state.learning_plan == [] and state.goal_status == "exploring"
    assert learning_goal_view(state)["text"] == objective


@pytest.mark.parametrize(
    "text", ["", "내용 익히기", "역사 학습", "이미 숙달했다", "무엇이 궁금해요?"]
)
def test_generic_steps_and_completion_claims_are_not_objectives(text):
    assert usable_objective(text) == ""


def test_current_activity_fills_missing_objective_without_provider_or_db_write():
    state = conversation()
    state.sources = [{"id": "tower", "name": "익산 미륵사지 석탑"}]
    state.messages = [
        ConversationMessage(
            role="assistant",
            text="설명",
            teaching={
                "source_id": "tower",
                "concept": "구조",
                "method": "local_guide",
            },
        )
    ]
    state.learning_plan = ["explain"]
    before = state.model_dump_json()
    view = learning_goal_view(state)
    assert view["ready"] and view["origin"] == "activity"
    assert "익산 미륵사지 석탑" in view["text"] and "구조" in view["text"]
    assert state.model_dump_json() == before


def test_simple_definition_has_a_small_goal_not_a_forced_course():
    state = conversation()
    update_learning_objective(state, LearningDecision(action="define", query="사당"))
    assert "사당" in state.learning_objective and state.learning_plan == []
    assert state.objective_origin == "activity"


def test_followup_comparison_change_replaces_old_objective_without_changing_anchor():
    state = conversation()
    update_contract(state, "다보탑과 다른 나라의 탑을 시대와 구조로 비교해줘")
    update_learning_objective(
        state,
        LearningDecision(action="compare", objective="다보탑의 시대를 비교해요."),
        ai_planned=True,
    )
    update_contract(state, "시대는 빼고 재료만 비교해줘")
    assert not state.learning_objective
    update_learning_objective(state, LearningDecision(action="ask"))
    assert "다보탑" in state.learning_objective and "재료" in state.learning_objective
    assert "시대" not in state.learning_objective and state.goal_status == "exploring"


def test_unavailable_ai_must_not_install_its_proposed_goal():
    state = conversation()
    update_learning_objective(state, LearningDecision(action="ask", objective="유산을 비교해요."))
    assert state.learning_objective == ""


@pytest.mark.parametrize(
    "message",
    ["다보탑을 호류지와 비교해줘", "다보탑이랑 호류지 비교해줘", "다보탑과 호류지를 비교해줘"],
)
def test_natural_comparison_keeps_requested_subject(message):
    state = conversation()
    update_contract(state, message)
    assert state.task_contract["subject"] == "다보탑"
    update_contract(state, "시대와 구조로 비교해줘")
    assert state.task_contract["subject"] == "다보탑"
    assert state.task_contract["categories"] == ["시대", "구조"]


@pytest.mark.parametrize(
    "message, subject",
    [
        ("나는 다보탑과 도지 오층탑을 재료로 비교하고 싶어", "다보탑"),
        ("혹시 저는 경복궁과 베르사유 궁전을 비교하고 싶어요", "경복궁"),
        ("우리는 석굴암하고 호류지를 비교해 볼래", "석굴암"),
        ("이번에는 ‘무령왕릉’과 해외 무덤을 비교해줘", "무령왕릉"),
        ("나주 정촌 고분과 다른 무덤을 비교해줘", "나주 정촌 고분"),
    ],
)
def test_speaker_prefix_and_quotes_are_not_part_of_the_heritage(message, subject):
    state = conversation()
    update_contract(state, message)
    assert state.task_contract["subject"] == subject


@pytest.mark.parametrize(
    "followup, expected",
    [
        ("시대는 빼줘. 재료만 비교해줘", ["재료"]),
        ("시대는 빼주세요", ["구조", "재료"]),
        ("구조도 제외해줘", ["시대", "재료"]),
        ("시대와 구조는 빼줘", ["재료"]),
        ("시대와 구조와 재료는 제외해줘", []),
        ("시대는 빼지 말고 재료와 비교해줘", ["시대", "재료"]),
    ],
)
def test_exclusion_followups_remove_only_the_requested_categories(followup, expected):
    state = conversation()
    update_contract(state, "다보탑과 도지 오층탑을 시대와 구조와 재료로 비교해줘")
    update_contract(state, followup)
    assert state.task_contract["subject"] == "다보탑"
    assert state.task_contract["categories"] == expected


def test_legacy_speaker_prefix_is_repaired_on_followup():
    state = conversation()
    state.task_contract = {"subject": "나는 다보탑", "categories": ["시대", "재료"]}
    update_contract(state, "시대는 빼줘")
    assert state.task_contract["subject"] == "다보탑"
    assert state.task_contract["categories"] == ["재료"]


def test_wrong_target_objective_does_not_replace_the_requested_anchor():
    state = conversation()
    update_contract(state, "다보탑과 해외 탑을 재료로 비교해줘")
    update_learning_objective(
        state,
        LearningDecision(action="compare", objective="경복궁과 베르사유 궁전의 재료를 비교해요."),
        ai_planned=True,
    )
    assert "다보탑" in state.learning_objective and state.objective_origin == "activity"


def test_objective_must_keep_the_explicit_comparison_criterion():
    state = conversation()
    update_contract(state, "다보탑과 해외 유산을 재료로 비교해줘")
    update_learning_objective(
        state,
        LearningDecision(action="compare", objective="다보탑과 다른 탑의 시대를 비교해요."),
        ai_planned=True,
    )
    assert "재료" in state.learning_objective and state.objective_origin == "activity"


def test_changing_criterion_keeps_requested_quiz_until_explicitly_cancelled():
    state = conversation()
    update_contract(state, "다보탑과 해외 유산을 시대와 구조로 비교하고 퀴즈도 해줘")
    update_contract(state, "재료만 비교해줘")
    assert state.task_contract["quiz_requested"]
    assert state.task_contract["categories"] == ["재료"]
    update_contract(state, "재료로 비교하고 퀴즈 없이 설명해줘")
    assert not state.task_contract["quiz_requested"]


def test_explicit_new_subject_wins_over_previous_subject_with_single_criterion():
    state = conversation()
    update_contract(state, "다보탑과 해외 유산을 시대와 구조로 비교해줘")
    update_contract(state, "경복궁과 해외 궁전을 재료만 비교해줘")
    assert state.task_contract["subject"] == "경복궁"
    assert state.task_contract["categories"] == ["재료"]


def test_planner_goal_and_plan_survive_api_storage_and_new_topic_clears_them(tmp_path, monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.main import app

    monkeypatch.setattr(get_settings(), "db_path", tmp_path / "planned-goals.db")
    initialize_database()
    objective = "미륵사지 석탑의 모양과 구조를 살펴보고 특징을 설명해요."
    decisions = iter(
        [
            LearningDecision(
                action="ask", objective=objective, plan=["read", "explain"], question="살펴봐요."
            ),
            LearningDecision(action="ask", question="어떤 주제가 궁금한가요?"),
        ]
    )
    monkeypatch.setattr(learning, "_model_decision", lambda _: next(decisions))
    with TestClient(app) as client:
        data = client.post("/api/learning/conversations").json()
        endpoint = f"/api/learning/conversations/{data['id']}"
        result = client.post(
            endpoint + "/turns",
            json={
                "request_id": str(uuid4()),
                "revision": 0,
                "text": "미륵사지 석탑을 배우고 싶어",
            },
        )
        assert result.status_code == 200
        stored = client.get(endpoint).json()
        assert stored["learning_objective"] == objective and stored["objective_origin"] == "ai"
        assert stored["learning_plan"] == ["read", "explain"]
        assert objective in client.get(f"/learn?conversation_id={data['id']}").text
        changed = client.post(
            endpoint + "/turns",
            json={
                "request_id": str(uuid4()),
                "revision": 1,
                "control": "change_topic",
            },
        ).json()
        assert changed["learning_objective"] == "" and changed["learning_plan"] == []


def test_goal_panel_is_always_present_and_old_source_goal_is_read_only(tmp_path, monkeypatch):
    from culturebridge.main import app

    monkeypatch.setattr(get_settings(), "db_path", tmp_path / "goals.db")
    initialize_database()
    with TestClient(app) as client:
        data = client.post("/api/learning/conversations").json()
        url = f"/learn?conversation_id={data['id']}"
        page = client.get(url)
        assert "이번 학습 목표" in page.text and "궁금한 주제를 함께 찾고 있어요" in page.text
        data["sources"] = [{"id": "tower", "name": "익산 미륵사지 석탑"}]
        data["messages"] = [
            {
                "role": "assistant",
                "text": "설명",
                "teaching": {
                    "source_id": "tower",
                    "concept": "구조",
                },
            }
        ]
        data["learning_plan"] = ["explain"]
        with transaction() as connection:
            connection.execute(
                "UPDATE learning_conversations SET state_json=? WHERE id=?",
                (json.dumps(data), data["id"]),
            )
        before = client.get(f"/api/learning/conversations/{data['id']}").json()
        page = client.get(url)
        assert "이번 학습 목표" in page.text and "이번 학습 계획" in page.text
        assert "모양과 구조에 관한 설명" in page.text
        assert client.get(f"/api/learning/conversations/{data['id']}").json() == before
