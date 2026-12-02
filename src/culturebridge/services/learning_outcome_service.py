"""Learner-controlled task constraints and conservative learning-outcome observations."""

import re

CATEGORY_TOKENS = r"종교적\s*배경|종교|시대|구조|재료"
CATEGORIES = ("시대", "구조", "재료", "종교적 배경")


def _without_speaker(text):
    return re.sub(
        r"^(?:(?:혹시|그럼|그러면|이번에는|이번엔|나는|저는|내가|제가|우리는|우리가|난|전)\s+)+",
        "",
        text.strip(),
    ).strip(" '\"‘’“”")


def _category_changes(text):
    included, excluded = set(), set()
    for match in re.finditer(CATEGORY_TOKENS, text):
        category = "종교적 배경" if match[0].startswith("종교") else match[0]
        tail = text[match.end() :]
        # A shared predicate applies to a list: "시대와 구조는 빼줘".
        prefix = rf"(?:\s*(?:와|과|및|,|·)\s*(?:{CATEGORY_TOKENS}))*"
        prefix += r"\s*(?:은|는|을|를|도)?\s*"
        removal = re.match(
            prefix + r"(?:빼(?!지\s*(?:마|말))|제외(?!하지\s*(?:마|말))|없이|말고|넣지\s*마)",
            tail,
        )
        (excluded if removal else included).add(category)
    return included - excluded, excluded


def _retire_course(conversation):
    """Keep the previous course as history, outside the new task's execution state."""
    if not conversation.course_progress:
        return
    conversation.course_history = (
        conversation.course_history
        + [{"progress": conversation.course_progress, "contract": conversation.task_contract}]
    )[-10:]
    conversation.course_progress = {}
    # Prevent legacy course recovery and assessments from reviving the previous goal.
    conversation.topic_start = len(conversation.messages)
    conversation.checkpoint, conversation.quiz_review, conversation.active_quiz = {}, {}, {}
    conversation.sources, conversation.search_results = [], []
    conversation.tool_observations, conversation.learning_artifacts = [], []


def update_contract(conversation, text):
    """Capture an explicit comparison anchor before search, not from a model's goal."""
    previous = conversation.task_contract
    included, excluded = _category_changes(text)
    if "비교" not in text and not (previous.get("subject") and excluded):
        return
    clean = _without_speaker(text)
    match = re.search(
        r"^(.{2,70}?)(?:(?:과|와|이랑|랑|하고)\s*|[을를]\s*(?:기준으로|.+?(?:과|와|이랑|랑)))",
        clean,
    )
    # A follow-up can change the comparison criterion without renaming its subject.
    followup = not match
    if match and match[1].strip() in {"시대", "구조", "재료", "종교", "종교적 배경"}:
        followup = True
    if re.match(rf"^(?:{CATEGORY_TOKENS})(?:은|는|을|를|만|도)\s*", clean):
        followup = True
    if followup:
        if not previous.get("subject"):
            return
        subject = previous["subject"]
    else:
        subject = match[1].strip()
    subject = _without_speaker(subject)
    if subject.replace(" ", "") in {"이유산", "이문화유산", "그유산", "선택한유산"}:
        if conversation.task_contract.get("subject"):
            subject = conversation.task_contract["subject"]
        elif len(conversation.sources) == 1:
            subject = conversation.sources[0]["name"]
        else:
            return  # No unique antecedent: do not invent a named anchor from a pronoun.
    if re.search(r"말고|아닌|제외|대신", subject):
        subject = re.split(r"말고|아닌|대신", subject)[-1].strip()
        if not subject or "제외" in subject:
            _retire_course(conversation)
            conversation.task_contract = {}
            return
        subject = _without_speaker(subject)
    if followup and not included:
        included = set(previous.get("categories", [])) - excluded
    categories = [category for category in CATEGORIES if category in included]
    if subject != previous.get("subject") or categories != previous.get("categories"):
        _retire_course(conversation)
        conversation.goal = text[:200]
        conversation.learning_objective, conversation.objective_origin = "", ""
        conversation.learning_plan = []
        conversation.goal_status = "exploring"
    conversation.task_contract = {
        "request": text[:1000],
        "subject": subject,
        "categories": categories,
        "quiz_requested": (
            "퀴즈" in text and not re.search(r"퀴즈\s*(?:없이|말고|빼고)", text)
            if "퀴즈" in text or not followup
            else previous.get("quiz_requested", False)
        ),
    }


def anchored_ids(conversation, known):
    from culturebridge.services.display_service import short_display_name

    subject = conversation.task_contract.get("subject", "")
    if not subject:
        return []
    normalized = re.sub(r"\s+", "", subject).casefold()
    return [
        identity
        for identity, row in known.items()
        if not row.get("metadata_only")
        and re.sub(r"\s+", "", short_display_name(row.get("name", "")))
        .casefold()
        .endswith(normalized)
    ]


def outcome_summary(conversation):
    """Activity completion is not mastery; compare observations only within one source/concept."""
    contract = conversation.task_contract
    required = set(contract.get("categories", []))
    comparisons = [a for a in conversation.learning_artifacts if a.get("kind") == "comparison"]
    suitable = [
        a
        for a in comparisons
        if a.get("suitable")
        and required <= set(a.get("shared_categories", []))
        and (not contract.get("subject") or a.get("contract_subject") == contract["subject"])
    ]
    evidence = []
    for concept, record in conversation.concepts.items():
        by_source = {}
        for item in record.get("observations", []):
            if (
                item.get("course_id") != conversation.course_progress.get("id")
                if conversation.course_progress
                else item.get("topic_start") != conversation.topic_start
            ):
                continue
            if item.get("disputed_by_learner") or len(item.get("quote", "").strip()) < 10:
                continue
            by_source.setdefault(item.get("source_id"), []).append(item)
        for source_id, observations in by_source.items():
            if not source_id:
                continue
            latest = observations[-1]
            improved = latest.get("judgment") == "tentative_support" and any(
                o.get("judgment") in {"possible_misconception", "unclear"}
                and o.get("revision", -1) < latest.get("revision", -1)
                for o in observations[:-1]
            )
            evidence.append(
                {
                    "concept": concept,
                    "source_id": source_id,
                    "latest_judgment": latest.get("judgment"),
                    "explanation_improved_observation": improved,
                    "after_quiz_review": bool(latest.get("history_id")),
                }
            )
    quiz = conversation.active_quiz
    quiz_matches_goal = not contract or quiz.get("comparison_id") in {
        a["id"] for a in suitable if a.get("id")
    }
    activities_complete = bool(suitable) and (
        not contract.get("quiz_requested") or bool(quiz.get("submitted") and quiz_matches_goal)
    )
    return {
        "comparison_goal_met": bool(suitable) if contract else None,
        "requested_activities_complete": activities_complete if contract else None,
        "quiz_submitted": bool(quiz.get("submitted") and quiz_matches_goal),
        "quiz_score": quiz.get("score") if quiz.get("submitted") else None,
        "quiz_total": quiz.get("total") if quiz.get("submitted") else None,
        "explanation_observations": evidence,
        "mastery_established": False,
        "educational_effect_established": False,
        "notice": "활동 완료나 한 번의 답변만으로 이해·학습 효과를 확정하지 않아요.",
    }
