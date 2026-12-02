import json
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from culturebridge.config import get_settings
from culturebridge.database import initialize_database, transaction
from culturebridge.domain.learning import (
    ConversationMessage,
    GeneratedCourse,
    LearningConversation,
    LearningDecision,
)
from culturebridge.services.conversation_course_service import (
    course_snapshot,
    current_step,
    install_course,
    record_explanation,
    record_understanding,
    select_step,
)
from culturebridge.services.learning_conversation_service import (
    create_conversation,
    delete_conversation,
)
from culturebridge.services.operation_service import session_owner

COURSE = GeneratedCourse(
    title="경복궁의 공간 읽기",
    objective="경복궁 전각의 쓰임을 원문으로 설명해요.",
    minutes=20,
    activities=["경복궁 근정전의 쓰임 읽기", "경회루의 쓰임 읽기", "두 공간의 쓰임 설명하기"],
    reflection="공간의 쓰임을 알려주는 표현은 무엇인가요?",
)
QUOTE = "근정전은 임금이 공식 행사를 하거나 신하들의 하례를 받던 곳이다."
SOURCE = {
    "id": "khs:test",
    "name": "경복궁 근정전",
    "url": "https://www.khs.go.kr/",
    "excerpts": [{"concept": "개요", "quote": QUOTE}],
    "reading_url": "/official",
}


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "db_path", tmp_path / "courses.db")
    initialize_database()


def state():
    value = create_conversation()
    install_course(value, COURSE, "beginner")
    return value


def test_legacy_course_view_is_read_only_and_course_survives_transcript_trimming():
    value = LearningConversation(
        id=uuid4(),
        revision=0,
        messages=[
            ConversationMessage(
                role="assistant",
                text="코스",
                teaching={
                    "method": "generated_course",
                    "level": "초급",
                    "course": COURSE.model_dump(),
                },
            )
        ],
    )
    before = value.model_dump_json()
    first = course_snapshot(value)
    assert first["id"] == course_snapshot(value)["id"]
    assert value.model_dump_json() == before
    value.course_progress = first
    value.messages = []
    assert (
        course_snapshot(LearningConversation.model_validate_json(value.model_dump_json())) == first
    )


def test_step_click_does_not_prove_understanding_and_stale_course_is_rejected():
    value = state()
    identity = value.course_progress["id"]
    select_step(value, identity, 1)
    assert current_step(value)["status"] == "active"
    value.sources = [SOURCE]
    value.checkpoint = {"concept": "개요"}
    record_explanation(value, SOURCE["id"], QUOTE, checked=True)
    assert current_step(value)["status"] == "awaiting_answer"
    checkpoint = {"course_id": identity, "course_step": 1}
    record_understanding(value, {**checkpoint, "course_step": 2}, "tentative_support")
    assert current_step(value)["status"] == "awaiting_answer"
    record_understanding(value, checkpoint, "possible_misconception")
    assert current_step(value)["status"] == "needs_review"
    record_understanding(value, checkpoint, "tentative_support")
    assert current_step(value)["status"] == "practised"
    install_course(value, COURSE, "beginner")
    with pytest.raises(ValueError):
        select_step(value, identity, 1)


def test_structured_step_request_is_owned_idempotent_and_survives_reload(monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.main import app

    decisions = iter(
        [
            LearningDecision(action="course", course=COURSE),
            LearningDecision(action="ask", question="근정전의 설명을 함께 읽어볼까요?"),
        ]
    )
    captured = []

    def planner(turn):
        captured.append(turn["conversation"].course_progress.copy())
        return next(decisions)

    monkeypatch.setattr(learning, "_model_decision", planner)
    with TestClient(app) as client:
        created = client.post("/api/learning/conversations").json()
        endpoint = f"/api/learning/conversations/{created['id']}"
        course = client.post(
            endpoint + "/turns",
            json={"request_id": str(uuid4()), "revision": 0, "text": "경복궁 코스를 만들어줘"},
        ).json()
        request = {
            "request_id": str(uuid4()),
            "revision": 1,
            "control": "course_step",
            "course_id": course["course_progress"]["id"],
            "course_step": 1,
        }
        first = client.post(endpoint + "/turns", json=request)
        assert first.status_code == 200
        repeated = client.post(endpoint + "/turns", json=request)
        assert repeated.json() == first.json()
        assert first.json()["course_progress"]["steps"][0]["attempts"] == 1
        assert captured[-1]["selected"] == 1
        assert client.get(endpoint).json()["course_progress"]["selected"] == 1
        page = client.get(f"/learn?conversation_id={created['id']}").text
        assert "대화에서 만든 학습 코스" in page and "1단계 학습하기" in page
        assert "자료 살펴보기" in page


def test_irrelevant_course_evidence_causes_replanning_before_explanation(monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.services import course_evidence_service as evidence

    value = state()
    select_step(value, value.course_progress["id"], 1)
    value.sources = [SOURCE]
    monkeypatch.setattr(get_settings(), "gemini_enabled", True)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "mock-only")
    monkeypatch.setattr(
        evidence,
        "_generate",
        lambda *args: evidence.StepEvidenceReview(relevant=False, reason="활동에 맞는 설명이 아님"),
    )
    script = iter(
        [
            LearningDecision(
                action="explain", source_id=SOURCE["id"], concept="개요", step_evidence_quote=QUOTE
            ),
            LearningDecision(action="ask", question="근정전의 공식 설명을 더 찾아볼까요?"),
        ]
    )
    monkeypatch.setattr(learning, "_model_decision", lambda _: next(script))
    from culturebridge.domain.learning import LearningTurn

    result = learning.run_learning_turn(
        value, LearningTurn(request_id=uuid4(), revision=0, text="이 단계 이어서 해줘")
    )
    assert result.messages[-1].text == "근정전의 공식 설명을 더 찾아볼까요?"
    assert not result.messages[-1].citations and current_step(result)["status"] == "active"


def test_course_quiz_keys_are_private_grading_review_and_deletion_are_owned(monkeypatch):
    from culturebridge.services import course_quiz_service as quiz

    value = state()
    select_step(value, value.course_progress["id"], 1)
    value.sources = [SOURCE]
    value.checkpoint = {"concept": "개요"}
    record_explanation(value, SOURCE["id"], QUOTE, checked=True)
    monkeypatch.setattr(get_settings(), "gemini_enabled", True)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "mock-only")
    draft = quiz.CourseQuestions(
        items=[
            quiz.CourseQuestion(
                question="자료에서 근정전은 어떤 곳으로 소개되나요?",
                choices=[
                    "공식 행사와 하례를 하던 곳",
                    "잠을 자던 곳",
                    "곡식을 보관하던 곳",
                    "배를 만들던 곳",
                ],
                correct_index=0,
                explanation=QUOTE,
                evidence_id=0,
            )
        ]
    )
    monkeypatch.setattr(
        quiz,
        "_generate",
        lambda schema, *args: (
            draft
            if schema is quiz.CourseQuestions
            else quiz.CourseQuizReview(supported=True, reason="근거와 일치")
        ),
    )
    status, _ = quiz.prepare_course_quiz(value, time.monotonic() + 30)
    assert status == "ok"
    assert "correct_index" not in json.dumps(value.active_quiz)
    token = session_owner.set("other-browser")
    try:
        with pytest.raises(ValueError):
            quiz.grade_course_quiz(value, [0])
    finally:
        session_owner.reset(token)
    select_step(value, value.course_progress["id"], 2)
    result = quiz.grade_course_quiz(value, [1])
    assert result["score"] == 0 and result["reviews"][0]["quote"] == QUOTE
    assert value.course_progress["steps"][0]["status"] == "needs_review"
    assert value.course_progress["steps"][1]["status"] == "active"
    assert quiz.review_course_quiz(value)[0] == "ok"
    assert value.quiz_review["items"][0]["source_id"].startswith("quiz-review:course:")
    delete_conversation(value.id)
    with transaction() as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM conversation_course_quizzes").fetchone()[0]
            == 0
        )


def test_explanation_answer_and_next_step_are_connected_through_api(monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.main import app
    from culturebridge.services import course_evidence_service as evidence
    from culturebridge.services import personalized_explanation_service as personal

    monkeypatch.setattr(get_settings(), "gemini_enabled", True)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "mock-only")
    monkeypatch.setattr(
        evidence,
        "_generate",
        lambda *args: evidence.StepEvidenceReview(relevant=True, reason="활동과 연결됨"),
    )
    monkeypatch.setattr(
        personal,
        "explain",
        lambda *args, **kwargs: (
            "근정전은 공식 행사와 하례를 하던 곳이에요.",
            {"method": "gemini_grounded_rewrite"},
        ),
    )

    def planner(turn):
        value = turn["conversation"]
        if not value.course_progress:
            return LearningDecision(action="course", course=COURSE)
        if value.checkpoint:
            assert learning._assessment(
                turn,
                LearningDecision(
                    action="check",
                    source_id=SOURCE["id"],
                    concept="개요",
                    assessment="tentative_support",
                    assessment_quote=QUOTE,
                    reason="답이 원문과 맞음",
                ),
            )
            return LearningDecision(
                action="ask", course_step=2, question="경회루의 쓰임을 살펴볼까요?"
            )
        value.sources = [SOURCE]
        return LearningDecision(
            action="check", source_id=SOURCE["id"], concept="개요", step_evidence_quote=QUOTE
        )

    monkeypatch.setattr(learning, "_model_decision", planner)
    with TestClient(app) as client:
        created = client.post("/api/learning/conversations").json()
        endpoint = f"/api/learning/conversations/{created['id']}/turns"
        first = client.post(
            endpoint,
            json={"request_id": str(uuid4()), "revision": 0, "text": "경복궁 코스를 만들어줘"},
        ).json()
        second = client.post(
            endpoint,
            json={
                "request_id": str(uuid4()),
                "revision": 1,
                "control": "course_step",
                "course_id": first["course_progress"]["id"],
                "course_step": 1,
            },
        ).json()
        assert second["course_progress"]["steps"][0]["status"] == "awaiting_answer"
        assert second["checkpoint"]["course_step"] == 1
        assert second["messages"][-1]["citations"][0]["quote"] == QUOTE
        assert "다른 유산과 비교" not in second["messages"][-1]["text"]
        third = client.post(
            endpoint,
            json={
                "request_id": str(uuid4()),
                "revision": 2,
                "text": "근정전은 공식 행사를 하고 신하의 하례를 받는 곳이에요.",
            },
        ).json()
        assert third["course_progress"]["steps"][0]["status"] == "practised"
        assert third["course_progress"]["selected"] == 2
        assert third["course_progress"]["steps"][1]["status"] == "active"


def test_rejected_course_questions_are_not_saved_or_shown(monkeypatch):
    from culturebridge.services import course_quiz_service as quiz

    value = state()
    select_step(value, value.course_progress["id"], 1)
    value.sources, value.checkpoint = [SOURCE], {"concept": "개요"}
    record_explanation(value, SOURCE["id"], QUOTE, checked=True)
    monkeypatch.setattr(get_settings(), "gemini_enabled", True)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "mock-only")
    draft = quiz.CourseQuestions(
        items=[
            quiz.CourseQuestion(
                question="근정전의 색깔은 무엇인가요?",
                choices=["빨강", "파랑", "검정", "하양"],
                correct_index=0,
                explanation="원문에 없는 색깔",
                evidence_id=0,
            )
        ]
    )
    monkeypatch.setattr(
        quiz,
        "_generate",
        lambda schema, *args: (
            draft
            if schema is quiz.CourseQuestions
            else quiz.CourseQuizReview(supported=False, reason="원문에 없는 사실")
        ),
    )
    assert quiz.prepare_course_quiz(value, time.monotonic() + 30)[0] == "insufficient"
    assert not value.active_quiz
    with transaction() as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM conversation_course_quizzes").fetchone()[0]
            == 0
        )


def test_step_request_does_not_replace_course_with_a_new_plan():
    from culturebridge.services.course_evidence_service import check_step_evidence

    value = state()
    identity = value.course_progress["id"]
    select_step(value, identity, 1)
    turn = {"conversation": value, "course_control": True}
    assert not check_step_evidence(turn, LearningDecision(action="course", course=COURSE))
    assert value.course_progress["id"] == identity
    assert not check_step_evidence(turn, LearningDecision(action="finish"))


def test_unstarted_course_cannot_finish_but_finished_steps_can():
    from culturebridge.services.course_evidence_service import check_step_evidence

    value = state()
    turn = {"conversation": value}
    assert value.course_progress["selected"] == 0
    assert not check_step_evidence(turn, LearningDecision(action="finish"))
    value.course_progress["steps"][0]["status"] = "practised"
    assert not check_step_evidence(turn, LearningDecision(action="finish"))
    for step in value.course_progress["steps"]:
        step["status"] = "practised"
    assert check_step_evidence(turn, LearningDecision(action="finish"))


@pytest.mark.parametrize(
    "learner_request",
    ["다보탑과 도지 오층탑을 재료로 비교해줘", "구조는 빼줘. 재료만 비교해줘"],
)
def test_changed_goal_archives_course_and_old_checkpoints_without_reviving_them(learner_request):
    from culturebridge.services.learning_outcome_service import update_contract

    value = state()
    value.task_contract = {"subject": "경복궁", "categories": ["구조"]}
    value.messages = [
        ConversationMessage(
            role="assistant",
            text="기존 코스",
            teaching={"method": "generated_course", "course": COURSE.model_dump()},
        )
    ]
    identity = value.course_progress["id"]
    select_step(value, identity, 1)
    value.sources = [SOURCE]
    value.checkpoint = {"course_id": identity, "course_step": 1, "quote": QUOTE}
    record_explanation(value, SOURCE["id"], QUOTE, checked=True)
    value.active_quiz = {"id": "old-course-quiz", "submitted": False}
    update_contract(value, learner_request)
    assert not value.course_progress and not course_snapshot(value)
    assert not value.checkpoint and not value.active_quiz and not value.sources
    assert value.goal == learner_request
    assert value.course_history[-1]["progress"]["id"] == identity
    assert value.course_history[-1]["progress"]["steps"][0]["evidence"][0]["quote"] == QUOTE
    restored = LearningConversation.model_validate_json(value.model_dump_json())
    assert not course_snapshot(restored) and restored.course_history == value.course_history
    with pytest.raises(ValueError):
        select_step(restored, identity, 1)


def test_incidental_definition_does_not_reset_the_course():
    from culturebridge.services.learning_outcome_service import update_contract

    value = state()
    value.task_contract = {"subject": "경복궁", "categories": ["구조"]}
    select_step(value, value.course_progress["id"], 1)
    before = value.model_dump_json()
    update_contract(value, "집무 공간이라는 말이 무슨 뜻이야?")
    assert value.model_dump_json() == before


def test_planner_replans_instead_of_finishing_an_unstarted_course(monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.domain.learning import LearningTurn

    value = state()
    decisions = iter(
        [
            LearningDecision(action="finish"),
            LearningDecision(action="ask", question="첫 활동부터 시작해 볼까요?"),
        ]
    )
    monkeypatch.setattr(learning, "_model_decision", lambda _: next(decisions))
    result = learning.run_learning_turn(
        value, LearningTurn(request_id=uuid4(), revision=0, text="코스 이어서 해줘")
    )
    assert result.messages[-1].text == "첫 활동부터 시작해 볼까요?"
    assert result.goal_status != "summarized"


@pytest.mark.parametrize("interrupt", [False, True])
def test_goal_switch_is_consistent_through_api_and_stop_keeps_previous_context(
    monkeypatch, interrupt
):
    from culturebridge.agents import learning
    from culturebridge.main import app
    from culturebridge.services.learning_conversation_service import request_learning_stop

    with TestClient(app) as client:
        value = LearningConversation.model_validate(
            client.post("/api/learning/conversations").json()
        )
        install_course(value, COURSE, "beginner")
        identity = value.course_progress["id"]
        select_step(value, identity, 1)
        value.task_contract = {"subject": "경복궁", "categories": ["구조"]}
        value.sources = [SOURCE]
        value.checkpoint = {"course_id": identity, "course_step": 1, "quote": QUOTE}
        value.messages = [
            ConversationMessage(
                role="assistant",
                text="기존 코스",
                teaching={"method": "generated_course", "course": COURSE.model_dump()},
            )
        ]
        with transaction() as connection:
            connection.execute(
                "UPDATE learning_conversations SET state_json=? WHERE id=?",
                (value.model_dump_json(), str(value.id)),
            )

        def planner(turn):
            current = turn["conversation"]
            assert current.task_contract["subject"] == "다보탑"
            assert not current_step(current) and not current.checkpoint and not current.sources
            assert not course_snapshot(current)
            if interrupt:
                request_learning_stop(value.id, value.revision)
            return LearningDecision(action="ask", question="다보탑의 재료를 함께 살펴볼까요?")

        monkeypatch.setattr(learning, "_model_decision", planner)
        endpoint = f"/api/learning/conversations/{value.id}"
        response = client.post(
            endpoint + "/turns",
            json={
                "request_id": str(uuid4()),
                "revision": 0,
                "text": "나는 다보탑과 도지 오층탑을 재료로 비교해줘",
            },
        )
        assert response.status_code == 200
        result = LearningConversation.model_validate(response.json())
        if interrupt:
            assert result.status == "paused"
            assert result.course_progress == value.course_progress
            assert result.task_contract == value.task_contract
            assert result.sources == value.sources and result.checkpoint == value.checkpoint
            assert result.course_history == value.course_history
        else:
            assert result.task_contract["subject"] == "다보탑"
            assert not result.course_progress and not result.checkpoint
            assert result.course_history[-1]["progress"]["id"] == identity
            assert not course_snapshot(result)
        assert client.get(endpoint).json() == result.model_dump(mode="json")


def test_course_quiz_rate_limit_stops_further_model_calls(monkeypatch):
    from culturebridge.agents import learning
    from culturebridge.domain.learning import LearningTurn
    from culturebridge.services import course_quiz_service as quiz

    value = state()
    select_step(value, value.course_progress["id"], 1)
    value.sources, value.checkpoint = [SOURCE], {"concept": "개요"}
    record_explanation(value, SOURCE["id"], QUOTE, checked=True)
    monkeypatch.setattr(get_settings(), "gemini_enabled", True)
    monkeypatch.setattr(get_settings(), "gemini_api_key", "mock-only")
    calls = []

    def planner(_):
        calls.append("planner")
        return LearningDecision(action="quiz")

    class RateLimitError(Exception):
        code = 429

    def generate(*args):
        calls.append("quiz")
        raise RateLimitError()

    monkeypatch.setattr(learning, "_model_decision", planner)
    monkeypatch.setattr(quiz, "_generate", generate)
    result = learning.run_learning_turn(
        value,
        LearningTurn(
            request_id=uuid4(),
            revision=0,
            control="course_quiz",
            course_id=value.course_progress["id"],
        ),
    )
    assert calls == ["planner", "quiz"]
    assert not result.active_quiz
    assert "한도" in result.notice
    assert current_step(result)["status"] == "awaiting_answer"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("pending_quiz", [False, True])
def test_course_screen_has_one_goal_and_contextual_actions(legacy, pending_quiz):
    from culturebridge.main import app

    with TestClient(app) as client:
        value = LearningConversation.model_validate(
            client.post("/api/learning/conversations").json()
        )
        value.objective_origin = "ai"
        value.learning_plan = ["search", "read", "quiz"]
        value.messages = [
            ConversationMessage(
                role="assistant",
                text="학습 코스를 준비했어요.",
                teaching={
                    "method": "generated_course",
                    "level": "초급",
                    "course": COURSE.model_dump(),
                },
            ),
            ConversationMessage(
                role="assistant",
                text="근정전의 쓰임을 살펴볼게요.",
                citations=[
                    {
                        "source_id": SOURCE["id"],
                        "title": SOURCE["name"],
                        "url": SOURCE["url"],
                        "quote": QUOTE,
                    }
                ],
            ),
        ]
        if not legacy:
            install_course(value, COURSE, "beginner")
            select_step(value, value.course_progress["id"], 1)
        value.learning_objective = "예전 대화에서 정한 별도의 목표예요."
        if pending_quiz:
            value.active_quiz = {
                "id": "render-only",
                "submitted": False,
                "items": [
                    {
                        "question": "근정전의 쓰임은 무엇인가요?",
                        "choices": [
                            {"id": i, "text": text}
                            for i, text in enumerate(["행사", "창고", "정원", "숙소"])
                        ],
                    }
                ],
            }
        with transaction() as connection:
            connection.execute(
                "UPDATE learning_conversations SET state_json=? WHERE id=?",
                (value.model_dump_json(), str(value.id)),
            )
        url = f"/learn?conversation_id={value.id}"
        before = client.get(f"/api/learning/conversations/{value.id}").json()
        page = client.get(url).text
        assert "코스 전체 목표" in page
        assert page.count(COURSE.objective) == 1
        assert value.learning_objective not in page
        assert "이번 학습 목표" not in page and "이번 학습 계획" not in page
        assert "학습 코스 만들기" not in page and "퀴즈 풀기" not in page
        assert "새 코스 만들기" in page and "1단계 학습하기" in page
        assert ("이 코스 퀴즈 만들기" in page) is not pending_quiz
        assert ("답안 제출하고 이어서 학습" in page) is pending_quiz
        assert ("지금 배우는 내용" in page) is not legacy
        assert client.get(f"/api/learning/conversations/{value.id}").json() == before
