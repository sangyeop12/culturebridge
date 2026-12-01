"""Learning intentions are distinct from activity plans and evidence of mastery."""

import re

from culturebridge.services.automatic_intent_service import safe_text

FOCUS = {
    "개요": "주요 특징",
    "시대": "만들어진 시기",
    "구조": "모양과 구조",
    "재료": "쓰인 재료",
    "종교적 배경": "종교와 관련된 설명",
}
FOCUS_TERMS = {
    "시대": ("시대", "시기", "연대", "언제"),
    "구조": ("구조", "모양", "형태"),
    "재료": ("재료", "소재", "무엇으로"),
    "종교적 배경": ("종교", "불교", "신앙"),
}
GENERIC = {
    "내용 익히기",
    "역사 배우기",
    "역사 학습",
    "학습하기",
    "이해하기",
    "관심사 찾기",
    "관심사 파악",
    "학습 주제 찾기",
    "주제 정하기",
    "목표 정하기",
    "학습 시작",
    "역사 입문",
}


def usable_objective(text):
    text = " ".join((text or "").split())[:200]
    if (
        len(text) < 5
        or text in GENERIC
        or not safe_text(text)
        or re.search(
            r"이해했다|숙달했다|달성했다|학습 완료|[?？]$|"
            r"(?:관심사|학습 주제|학습 목표).*(?:파악|정하기|찾기)",
            text,
        )
    ):
        return ""
    return text


def activity_objective(state, decision=None):
    """Describe a known current activity, without claiming AI authored it."""
    if decision and decision.action == "define" and decision.query:
        return f"‘{decision.query}’의 뜻을 알아보고, 문장에서 어떻게 쓰이는지 살펴봐요."
    contract = state.task_contract
    if contract.get("subject"):
        categories = "·".join(contract.get("categories", [])) or "특징"
        return (
            f"{contract['subject']} 기준 비교: {categories} 특징을 함께 살펴보고 차이를 설명해요."
        )
    source_id = decision.source_id if decision else ""
    concept = decision.concept if decision else ""
    if not source_id:
        for message in reversed(state.messages[state.topic_start :]):
            if message.role == "assistant":
                source_id = message.teaching.get("source_id") or next(
                    (c.get("source_id", "") for c in message.citations if c.get("source_id")), ""
                )
            if source_id:
                concept = message.teaching.get("concept", "개요")
                break
    source = next((s for s in state.sources if s["id"] == source_id), None)
    if source and source.get("name"):
        focus = FOCUS.get(concept, "주요 특징")
        return f"{source['name']}: {focus}에 관한 설명을 읽고, 특징을 내 말로 설명해요."
    return ""


def update_learning_objective(state, decision, *, ai_planned=False):
    if decision.action == "stop":
        return
    proposed = usable_objective(decision.objective) if ai_planned else ""
    subject = state.task_contract.get("subject", "")
    if proposed and subject and re.sub(r"\s+", "", subject) not in re.sub(r"\s+", "", proposed):
        proposed = ""
    if proposed and any(
        not any(term in proposed for term in FOCUS_TERMS.get(category, (category,)))
        for category in state.task_contract.get("categories", [])
    ):
        proposed = ""
    if proposed:
        state.learning_objective, state.objective_origin = proposed, "ai"
        return
    activity = activity_objective(state, decision)
    if activity and (not state.learning_objective or state.objective_origin != "ai"):
        state.learning_objective, state.objective_origin = activity[:200], "activity"
    elif not state.learning_objective and ai_planned and usable_objective(decision.goal):
        state.learning_objective, state.objective_origin = usable_objective(decision.goal), "ai"


def learning_goal_view(state):
    """Read-only compatibility for existing records. Never call a provider on page load."""
    text = usable_objective(state.learning_objective)
    origin = state.objective_origin
    if not text:
        text = usable_objective(activity_objective(state))
        origin = "activity" if text else ""
    if not text:
        text = usable_objective(state.goal)
        origin = "activity" if text else ""
    return {"text": text, "origin": origin, "ready": bool(text)}
