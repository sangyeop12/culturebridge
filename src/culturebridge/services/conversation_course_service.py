"""Persistent course execution, independent of transcript retention and AI prose."""

import json
from uuid import NAMESPACE_URL, uuid4, uuid5

from culturebridge.domain.learning import GeneratedCourse


def course_snapshot(state):
    if state.course_progress:
        return state.course_progress
    # Read-only compatibility for courses created before execution state existed.
    for message in reversed(state.messages[state.topic_start :]):
        if message.role == "assistant" and message.teaching.get("method") == "generated_course":
            try:
                course = GeneratedCourse.model_validate(message.teaching["course"])
            except (KeyError, ValueError):
                continue
            identity = str(uuid5(NAMESPACE_URL, str(state.id) + course.model_dump_json()))
            return new_progress(course, message.teaching.get("level", "초급"), identity)
    return {}


def new_progress(course, level, identity=None):
    return {
        "id": identity or str(uuid4()),
        "course": course.model_dump(),
        "level": {"초급": "beginner", "중급": "intermediate", "고급": "advanced"}.get(level, level),
        "selected": 0,
        "steps": [
            {"instruction": text, "status": "planned", "evidence": [], "attempts": 0}
            for text in course.activities
        ],
    }


def install_course(state, course, level):
    state.course_progress = new_progress(course, level)
    state.checkpoint = {}
    state.active_quiz, state.quiz_review = {}, {}


def current_step(state):
    progress = state.course_progress
    selected = progress.get("selected", 0)
    steps = progress.get("steps", [])
    return steps[selected - 1] if 0 < selected <= len(steps) else None


def planning_context(state):
    progress = state.course_progress
    if not progress:
        return {}
    return {
        "id": progress["id"],
        "title": progress["course"]["title"],
        "objective": progress["course"]["objective"],
        "level": progress["level"],
        "selected": progress["selected"],
        "steps": [
            {
                "instruction": step["instruction"],
                "status": step["status"],
                "evidence_count": len(step["evidence"]),
                "sources": [
                    {"source_id": e["source_id"], "name": e.get("name", "")}
                    for e in step["evidence"][-2:]
                ],
            }
            for step in progress["steps"]
        ],
    }


def select_step(state, identity, number):
    progress = course_snapshot(state)
    if state.status == "paused" or identity != progress.get("id"):
        raise ValueError("현재 코스에서 학습할 활동을 선택해 주세요.")
    if not 1 <= number <= len(progress["steps"]):
        raise ValueError("코스의 활동 번호를 확인해 주세요.")
    # JSON copy also keeps legacy read-only rendering from changing stored records.
    state.course_progress = json.loads(json.dumps(progress, ensure_ascii=False))
    state.course_progress["selected"] = number
    step = current_step(state)
    step["status"] = "active"
    step["attempts"] += 1
    state.checkpoint = {}
    state.learning_objective = progress["course"]["objective"]
    state.objective_origin = "ai"
    return (
        f"현재 코스 ‘{progress['course']['title']}’의 {number}단계를 진행해 주세요. "
        f"코스 목표: {progress['course']['objective']} 활동: {step['instruction']}"
    )


def record_explanation(state, source_id, quote, *, checked):
    step = current_step(state)
    if not step or not checked:
        return
    source = next((s for s in state.sources if s["id"] == source_id), {})
    evidence = {
        "source_id": source_id,
        "quote": quote,
        "name": source.get("name", ""),
        "url": source.get("url", ""),
        "concept": state.checkpoint.get("concept", "개요"),
        "step": state.course_progress["selected"],
    }
    if evidence not in step["evidence"]:
        step["evidence"] = (step["evidence"] + [evidence])[-5:]
    step["status"] = "awaiting_answer"


def record_understanding(state, checkpoint, judgment):
    step = current_step(state)
    if not step or checkpoint.get("course_id") != state.course_progress.get("id"):
        return
    if checkpoint.get("course_step") != state.course_progress.get("selected"):
        return
    if not step["evidence"]:
        return
    step["status"] = {
        "tentative_support": "practised",
        "possible_misconception": "needs_review",
        "unclear": "awaiting_answer",
    }.get(judgment, step["status"])
