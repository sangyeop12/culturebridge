"""Conversation UI. Routine rendering never invokes remote AI or searches."""

from uuid import uuid4

from nicegui import ui

from culturebridge.domain.learning import LearningTurn
from culturebridge.services.conversation_course_service import course_snapshot
from culturebridge.services.learner_text_service import learner_text
from culturebridge.services.learning_conversation_service import (
    ConversationConflictError,
    ConversationNotFoundError,
    create_conversation,
    get_conversation,
    request_learning_stop,
    send_learning_turn,
)
from culturebridge.services.learning_goal_service import learning_goal_view
from culturebridge.services.learning_preferences import get_preferences, present_message
from culturebridge.services.operation_service import OperationBusyError
from culturebridge.ui.copy import service_text
from culturebridge.ui.learner_copy import error_notice
from culturebridge.ui.learning_controls import voice_controls


def learning_entry(worker):
    with ui.column().classes("cb-welcome w-full gap-3"):
        ui.icon("account_balance", size="30px").classes("cb-welcome-mark")
        ui.label("오늘은 무엇을 알아볼까요?").classes("cb-title text-3xl").props(
            "role=heading aria-level=1"
        )
        ui.label("역사 이야기부터 세계의 문화유산까지, 질문 하나로 시작해요.").classes("cb-muted")
    with ui.card().classes("cb-card cb-learning-start w-full p-6 gap-4").props("id=history-start"):
        prompt = (
            ui.textarea(
                label="어떤 이야기가 궁금한가요?",
                placeholder="예: 역사를 잘 모르는데 어디부터 시작할까?",
            )
            .props("outlined autogrow maxlength=1000")
            .classes("w-full cb-entry-prompt")
        )
        with ui.row().classes("cb-prompt-examples gap-2").props('aria-label="질문 예시"'):
            for label, question in (
                ("역사 입문", "역사를 처음 배우는데 어디부터 시작하면 좋을까요?"),
                (
                    "학습 코스 만들기",
                    "처음 배우는 사람을 위한 다보탑 비교 학습 코스를 만들어 주세요.",
                ),
                (
                    "퀴즈 만들기",
                    "다보탑과 해외의 탑을 공식 자료로 비교하고, "
                    "그 근거로 퀴즈 5문항을 만들어 주세요.",
                ),
                ("문화유산 비교", "다보탑과 다른 나라의 탑은 무엇이 다른가요?"),
                ("인물·사건 탐구", "세종대왕에 관한 공식 자료를 찾아주세요."),
            ):
                ui.button(label, on_click=lambda _, text=question: prompt.set_value(text)).props(
                    "outline no-caps"
                )
        with ui.expansion("말로 질문하기", icon="mic").classes("w-full"):
            mic = voice_controls(prompt)

        with ui.row().classes("cb-thinking items-center gap-2") as starting:
            ui.spinner(size="20px", color="primary")
            ui.label("질문에 맞는 자료와 설명을 준비하고 있어요.")
        starting.set_visibility(False)

        async def start():
            if not (prompt.value or "").strip():
                ui.notify("궁금한 점이나 관심사를 들려주세요.", color="warning")
                return
            button.disable()
            mic.disable()
            starting.set_visibility(True)
            ui.run_javascript("window.CultureBridgeVoice?.cancel()")
            try:
                conversation = await worker(create_conversation)
                await worker(
                    send_learning_turn,
                    conversation.id,
                    LearningTurn(request_id=uuid4(), revision=0, text=prompt.value),
                )
                ui.navigate.to(f"/learn?conversation_id={conversation.id}")
            except (ValueError, OperationBusyError):
                ui.notify("대화를 시작하지 못했어요. 잠시 뒤 다시 시도해 주세요.", color="warning")
            finally:
                starting.set_visibility(False)
                button.enable()
                mic.enable()

        with ui.row().classes("cb-start-actions"):
            button = ui.button("함께 알아보기", on_click=start, icon="arrow_forward").props(
                "unelevated"
            )
        with ui.expansion("어떤 자료로 배우나요?").classes("w-full"):
            ui.label(
                "한국 문화유산은 국가유산청 자료, 세계유산 검색은 UNESCO 등재 목록을 이용해요."
            )
            ui.label(
                "해외 상세 학습은 연결된 개별 유산 자료를 사용해요. "
                "모든 해외 유산을 지원하는 것은 아니에요."
            )
            ui.label(
                "인물·사건은 ‘신편 한국사’ 검색 결과에서 공식 원문으로 이동해 읽어요. "
                "해당 본문을 AI가 읽거나 요약하지는 않아요."
            )


def learning_chat(worker, conversation_id=""):
    state = None
    if conversation_id:
        try:
            state = get_conversation(conversation_id)
        except ConversationNotFoundError:
            ui.label("이 대화를 찾을 수 없어요. 이 브라우저의 대화 목록에서 다시 골라주세요.")
            ui.link("대화 목록으로", "/learn")
            return
    if state is None:
        learning_entry(worker)
        return

    from culturebridge.services.conversation_title_service import conversation_title

    ui.label(conversation_title(state.model_dump())).classes("cb-title text-3xl").props(
        "role=heading aria-level=1"
    )
    ui.link("대화 목록으로", "/learn")
    if state.quiz_review:
        ui.link("퀴즈 해설과 학습 기록으로", "/learning-history")
        ui.label(
            "퀴즈 문항·답안·채점 근거로 복습해요. 대화를"
            " 보내면 AI가 이 내용을 함께 참고할 수 있"
            "어요."
        ).classes("cb-muted")
    transcript = ui.column().classes("cb-transcript w-full gap-4")
    with (
        ui.row()
        .classes("cb-thinking items-center gap-2")
        .props("role=status aria-live=polite") as thinking
    ):
        ui.spinner(size="20px", color="primary")
        status = ui.label().classes("cb-muted")
    thinking.set_visibility(False)
    feedback = ui.label().classes("cb-muted").props("role=alert aria-live=polite")
    feedback.set_visibility(False)
    with ui.column().classes("cb-composer-dock w-full gap-2") as composer:
        prompt = (
            ui.textarea(label="이야기 이어가기")
            .props("outlined autogrow maxlength=1000")
            .classes("cb-composer w-full")
        )
        with ui.expansion("말로 질문하기", icon="mic").classes("cb-chat-options"):
            controls = [voice_controls(prompt)]
    feedback.move(composer, target_index=0)
    pending = None
    busy = False
    send_button = None
    quiz_controls = []

    async def submit(
        control="message",
        source_id="",
        answers=None,
        course_activity=None,
        course_id="",
        course_step=0,
    ):
        nonlocal state, pending, busy
        if busy:
            return
        text = (
            ""
            if control in {"course_step", "course_quiz"}
            else course_activity or control_text(control, prompt.value or "")
        )
        if control in {"message", "correct"} and not text:
            ui.notify("내용을 입력해 주세요.", color="warning")
            return
        # Keep the same ID after an uncertain transport failure; never duplicate a turn on retry.
        signature = (
            state.revision,
            text,
            control,
            source_id,
            tuple(answers or []),
            course_id,
            course_step,
        )
        if pending is None or pending[0] != signature:
            pending = (
                signature,
                LearningTurn(
                    request_id=uuid4(),
                    revision=state.revision,
                    text=text,
                    control=control,
                    source_id=source_id,
                    answers=answers or [],
                    course_id=course_id,
                    course_step=course_step,
                ),
            )
        busy = True
        ui.run_javascript("window.CultureBridgeVoice?.cancel()")
        for button in controls + quiz_controls:
            button.disable()
        feedback.set_visibility(False)
        status.set_text("질문에 맞는 자료와 설명을 준비하고 있어요.")
        thinking.set_visibility(True)
        try:
            state = await worker(send_learning_turn, state.id, pending[1])
            if course_activity is None and control in {"message", "correct", "change_topic"}:
                prompt.set_value("")
            pending = None
            render()
            status.set_text("")
        except ConversationConflictError:
            state = await worker(get_conversation, state.id)
            pending = None
            render()
            feedback.set_text("대화가 바뀌었어요. 최신 내용을 확인한 뒤 다시 보내주세요.")
            feedback.set_visibility(True)
        except (ValueError, OperationBusyError) as exc:
            feedback.set_text(error_notice(exc))
            feedback.set_visibility(True)
        except Exception:
            feedback.set_text(
                "처리 결과를 확인하지 못했어요. 같은 내용으로 다시 보내면 중복을 확인해요."
            )
            feedback.set_visibility(True)
        finally:
            busy = False
            thinking.set_visibility(False)
            for button in controls + quiz_controls:
                button.enable()

    def render():
        nonlocal quiz_controls
        quiz_controls = []
        preferences = get_preferences()
        transcript.clear()
        with transcript:
            progress = course_snapshot(state)
            if not progress:
                goal = learning_goal_view(state)
                with ui.card().classes("cb-card w-full gap-2").props('aria-label="이번 학습 목표"'):
                    ui.label("이번 학습 목표").classes("cb-title text-lg")
                    ui.label(goal["text"] if goal["ready"] else "궁금한 주제를 함께 찾고 있어요.")
                    ui.label(
                        "대화에 따라 목표를 함께 조정해요."
                        if goal["origin"] == "ai"
                        else "지금 살펴보는 자료·활동을 바탕으로 정리한 목표예요."
                        if goal["ready"]
                        else "무엇이 궁금한지 이야기하면 구체적인 목표를 정해요."
                    ).classes("cb-muted text-sm")
            if progress:
                course = progress["course"]
                with (
                    ui.card()
                    .classes("cb-card w-full gap-3")
                    .props('aria-label="대화에서 만든 학습 코스"')
                ):
                    ui.label(learner_text(course["title"])).classes("cb-title text-xl")
                    ui.label("코스 전체 목표").classes("cb-muted text-sm")
                    ui.label(learner_text(course["objective"]))
                    statuses = {
                        "planned": "학습 전",
                        "active": "자료 살펴보기",
                        "awaiting_answer": "내 생각 설명하기",
                        "practised": "내용 확인함",
                        "needs_review": "다시 살펴보기",
                        "skipped": "건너뜀",
                    }
                    selected = progress.get("selected", 0)
                    if selected:
                        step = progress["steps"][selected - 1]
                        ui.label(
                            f"지금 배우는 내용 · {selected}단계 / {len(progress['steps'])}단계"
                        ).classes("cb-muted text-sm")
                        ui.label(learner_text(step["instruction"]))
                        ui.label(statuses.get(step["status"], "학습 전")).classes(
                            "cb-muted text-sm"
                        )
                    with ui.expansion("전체 학습 코스", value=not selected).classes("w-full"):
                        for number, step in enumerate(progress["steps"], 1):
                            ui.label(f"{number}. {learner_text(step['instruction'])}")
                            ui.label(statuses.get(step["status"], "학습 전")).classes(
                                "cb-muted text-sm"
                            )
                            if state.status != "paused":
                                quiz_controls.append(
                                    ui.button(
                                        f"{number}단계 학습하기",
                                        on_click=lambda _, n=number, identity=progress["id"]: (
                                            submit("course_step", course_id=identity, course_step=n)
                                        ),
                                    ).props("outline no-caps")
                                )
                        ui.label("마무리 질문 · " + learner_text(course["reflection"])).classes(
                            "cb-muted"
                        )
                    if state.status != "paused" and not (
                        state.active_quiz and not state.active_quiz.get("submitted")
                    ):
                        quiz_controls.append(
                            ui.button(
                                "이 코스 퀴즈 만들기",
                                on_click=lambda _, identity=progress["id"]: submit(
                                    "course_quiz", course_id=identity
                                ),
                                icon="quiz",
                            ).props("outline no-caps")
                        )
            if state.learning_plan and not progress:
                labels = {
                    "search": "자료 찾기",
                    "read": "근거 읽기",
                    "explain": "내용 익히기",
                    "compare": "유사점과 차이점",
                    "quiz": "학습 확인",
                    "review": "복습",
                }
                with ui.expansion("이번 학습 계획").classes("w-full"):
                    for index, action in enumerate(state.learning_plan, 1):
                        ui.label(f"{index}. {labels.get(action, action)}")
                    ui.label(
                        "찾은 자료와 내가 설명한 내용에 따라 계획을 조절해요. "
                        "계획을 마쳤다고 모두 이해한 것은 아니에요."
                    )
            if state.notice:
                ui.label("마지막 요청 결과: " + display_notice(state.notice)).classes(
                    "cb-muted"
                ).props("role=status")
            if state.status == "paused":
                ui.label("잠시 멈춘 대화예요. ‘이어서 학습’을 누르면 다시 시작해요.")
            for message_index, message in enumerate(state.messages):
                with ui.card().classes(
                    "cb-card cb-message w-full "
                    + ("cb-message-user" if message.role == "user" else "cb-message-assistant")
                ):
                    ui.label("나" if message.role == "user" else "컬처브릿지").classes(
                        "font-semibold"
                    )
                    method = message.teaching.get("method")
                    if message.role == "assistant" and method in {
                        "gemini_grounded_rewrite",
                        "gemini_failed",
                        "local_guide",
                    }:
                        ui.label(
                            "공식 자료를 바탕으로 풀어 쓴 설명이에요."
                            if method == "gemini_grounded_rewrite"
                            else "공식 원문을 함께 읽어봐요."
                            if method == "gemini_failed"
                            else "공식 자료에서 확인한 내용이에요."
                            if message.teaching.get("failure_kind")
                            else "공식 자료에서 확인한 내용이에요."
                        ).classes("cb-muted text-xs")
                    if method == "generated_course" and message.teaching.get("course"):
                        course = message.teaching["course"]
                        if progress and course == progress["course"]:
                            ui.label(
                                "학습 코스를 준비했어요. 위에서 배울 내용과 활동을 확인해 보세요."
                            )
                        else:
                            with ui.expansion("이때 정한 학습 계획").classes("w-full"):
                                ui.label(learner_text(course["title"]))
                                ui.label(f"{message.teaching['level']} · 약 {course['minutes']}분")
                                ui.label(learner_text(course["objective"]))
                                for index, step in enumerate(course["activities"], 1):
                                    ui.label(f"{index}. {learner_text(step)}")
                    else:
                        ui.label(message_body(message, preferences)).classes("cb-message-body")
                    glossary = explanation_glossary(message)
                    if glossary:
                        with ui.expansion("어려운 말 풀이"):
                            for term, meaning in glossary.items():
                                ui.label(term + ": " + meaning)
                    if message.kind == "dictionary" and message.citations:
                        ui.label("출처: 국립국어원 표준국어대사전 · 뜻풀이 원문 그대로")
                        ui.link(
                            "CC BY-SA 2.0 대한민국",
                            message.citations[0]["license_url"],
                            new_tab=True,
                        )
                    if message.citations:
                        with ui.expansion("설명의 공식 근거 · 원문 보기").classes("w-full"):
                            for citation in message.citations:
                                with ui.column().classes("cb-citation w-full gap-1"):
                                    ui.label(citation["quote"]).style("white-space:pre-wrap")
                                    ui.link(citation["title"], citation["url"], new_tab=True)
                                    if citation.get("license_url"):
                                        ui.link(
                                            citation["license_name"],
                                            citation["license_url"],
                                            new_tab=True,
                                        )
                                        ui.label(
                                            "뜻풀이 원문 그대로 · "
                                            "용례와 멀티미디어는 수집하지 않아요."
                                        )
                    for suggestion in message.suggestions:
                        ui.link(
                            suggestion["label"],
                            suggestion["url"],
                            new_tab=suggestion["url"].startswith(("https://", "http://")),
                        )
                    if (
                        message_index == len(state.messages) - 1
                        and message_index >= state.topic_start
                        and state.status != "paused"
                        and message.role == "assistant"
                        and message.kind == "dialogue"
                        and message.citations
                        and not progress
                    ):
                        subject = message.citations[0]["title"][:160]
                        actions = [
                            (
                                "학습 코스 만들기",
                                "auto_stories",
                                f"‘{subject}’을 주제로 학습 코스를 만들어 주세요.",
                            )
                        ]
                        if not state.active_quiz or state.active_quiz.get("submitted"):
                            actions.insert(
                                0,
                                (
                                    "퀴즈 풀기",
                                    "quiz",
                                    f"‘{subject}’에 대해 방금 배운 내용을 확인할 퀴즈를 "
                                    "공식 자료를 근거로 5문항 만들어 주세요.",
                                ),
                            )
                        with ui.row().classes("w-full gap-2").props('aria-label="이어서 학습"'):
                            for label, icon, request in actions:
                                quiz_controls.append(
                                    ui.button(
                                        label,
                                        icon=icon,
                                        on_click=lambda _, text=request: submit(
                                            course_activity=text
                                        ),
                                    ).props("outline no-caps")
                                )
            if (
                state.active_quiz
                and not state.active_quiz.get("submitted")
                and state.status != "paused"
            ):
                with ui.card().classes("cb-card w-full gap-4"):
                    ui.label("배운 내용 확인하기").classes("cb-title text-xl")
                    radios = []
                    for number, item in enumerate(state.active_quiz["items"], 1):
                        ui.label(f"{number}. {item['question']}")
                        radios.append(
                            ui.radio({c["id"]: c["text"] for c in item["choices"]}).props(
                                f'aria-label="대화 퀴즈 {number}번 선택지"'
                            )
                        )

                    async def answer_quiz():
                        answers = [radio.value for radio in radios]
                        if any(answer is None for answer in answers):
                            ui.notify("모든 문항에 답해 주세요.", color="warning")
                            return
                        await submit("submit_quiz", answers=answers)

                    quiz_controls.append(
                        ui.button("답안 제출하고 이어서 학습", on_click=answer_quiz)
                    )
                    ui.label("답안은 직접 골라요. 제출 후 결과에 맞춰 다음 활동을 계획해요.")
            if state.active_quiz.get("submitted") and state.active_quiz.get("feedback"):
                with ui.expansion("퀴즈 해설 읽기").classes("w-full"):
                    for answer in state.active_quiz["feedback"]:
                        ui.label(f"{answer['number']}. {learner_text(answer['question'])}")
                        ui.label("정답 · " + learner_text(answer["correct_answer"]))
                        ui.label(learner_text(answer["explanation"], quotes=[answer["quote"]]))
                        with ui.expansion("공식 원문 근거"):
                            ui.label(answer["quote"])
                            ui.link("공식 자료 읽기", answer["url"], new_tab=True)
            if state.tool_observations:
                with ui.expansion("살펴본 자료와 학습 활동").classes("w-full"):
                    status_names = {
                        "ok": "확인",
                        "empty": "결과 없음",
                        "error": "연결 확인 필요",
                        "blocked": "조건 확인 필요",
                        "insufficient": "근거 부족",
                        "duplicate": "중복 방지",
                        "waiting": "답변 기다림",
                        "budget": "이번 탐색 종료",
                    }
                    for entry in state.tool_observations[-12:]:
                        name = {
                            "search": "국내 유산 찾기",
                            "search_world": "해외 유산 찾기",
                            "search_history": "인물·사건 찾기",
                            "read": "공식 근거 읽기",
                            "define": "용어 찾기",
                            "discover": "비교 후보 찾기",
                            "compare": "근거 비교",
                            "quiz": "확인 퀴즈",
                            "review_quiz": "오답 근거 읽기",
                            "submit_quiz": "답안 채점",
                        }.get(entry["tool"], "학습 활동")
                        ui.label(name + " · " + status_names.get(entry["status"], "추가 확인"))
            if state.search_results:
                with ui.expansion("찾은 공식 자료 살펴보기").classes("w-full"):
                    for result in state.search_results:
                        if result.get("metadata_only"):
                            ui.link(result["name"], result["reading_url"], new_tab=True)
                            ui.label(
                                "신편 한국사 검색 결과 · 공식 원문에서 읽기"
                                if result.get("catalogue") == "history"
                                else "세계유산 등재 목록 · 공식 사이트에서 읽기"
                            ).classes("cb-muted")
                            if result.get("match_note"):
                                ui.label(result["match_note"]).classes("cb-muted text-sm")
                        else:
                            ui.button(
                                result["name"],
                                on_click=lambda _, identity=result["id"]: submit(
                                    "read_source", identity
                                ),
                            ).props("flat no-caps")
            if state.quiz_review.get("items"):
                with ui.expansion("다른 문항 다시 살펴보기").classes("w-full"):
                    ui.label("점수나 한 번의 오답만으로 이해도를 확정하지 않아요.")
                    for item in state.quiz_review["items"]:
                        number = str(item["number"])
                        ui.button(
                            f"{number}번 · {item['question']}",
                            on_click=lambda _, n=number: submit("review_question", n),
                        ).props("outline no-caps")
            if state.concepts or state.task_contract:
                from culturebridge.services.learning_outcome_service import outcome_summary

                outcomes = outcome_summary(state)
                with ui.expansion("이번 학습에서 확인한 점"):
                    ui.label(outcomes["notice"])
                    if outcomes["comparison_goal_met"] is not None:
                        ui.label(
                            "선택한 비교 항목의 양쪽 근거를 확보했어요."
                            if outcomes["comparison_goal_met"]
                            else "선택한 비교 항목의 근거를 더 확인해야 해요."
                        )
                    for item in outcomes["explanation_observations"]:
                        if item["explanation_improved_observation"]:
                            ui.label(item["concept"] + ": 이전보다 자료의 근거에 맞게 설명했어요.")
            if state.concepts:
                with ui.expansion("지금까지의 이해도 살펴보기"):
                    ui.label(
                        "점수나 확정된 평가가 아니에요. "
                        "다르게 느끼면 바로잡을 내용을 입력해 주세요."
                    )
                    labels = {
                        "tentative_support": "설명을 이해한 근거가 일부 있어요",
                        "possible_misconception": "다시 살펴볼 부분이 있어요",
                        "unclear": "아직 판단하기 어려워요",
                        "disputed_by_learner": "정정 요청으로 다시 확인 중이에요",
                    }
                    for concept, record in state.concepts.items():
                        ui.label(concept + ": " + labels.get(record["status"], "추가 확인 필요"))
                        for observation in record["observations"]:
                            if observation.get("question_number"):
                                ui.label(
                                    f"퀴즈 복습 {observation['question_number']}번에서 나눈 설명"
                                )
                            ui.label("내 설명: " + observation["learner_text"])
                            ui.label("확인 근거: " + observation["quote"])
        if send_button is not None:
            send_button.set_text("이어서 학습" if state.status == "paused" else "보내기")
            send_button.props("icon=play_arrow" if state.status == "paused" else "icon=send")

    async def stop():
        if not busy:
            await submit("stop")
            return
        try:
            await worker(request_learning_stop, state.id, state.revision)
            status.set_text("중단을 요청했어요. 진행 중인 응답을 정리한 뒤 멈춰요.")
        except (ConversationNotFoundError, ConversationConflictError):
            status.set_text("요청이 끝났거나 대화가 바뀌었어요. 최신 내용을 확인해 주세요.")

    render()
    with composer, ui.row().classes("cb-composer-actions flex-wrap"):
        send_button = ui.button(
            "이어서 학습" if state.status == "paused" else "보내기",
            icon="play_arrow" if state.status == "paused" else "send",
            on_click=lambda: submit("resume" if state.status == "paused" else "message"),
        ).props("unelevated")
        controls.append(send_button)
        ui.button("잠시 중단", on_click=stop).props("outline no-caps")
    with composer, ui.expansion("학습 진행 방식 바꾸기", icon="tune").classes("cb-chat-options"):
        with ui.row().classes("flex-wrap gap-2"):
            controls.append(
                ui.button(
                    "새 코스 만들기",
                    icon="auto_stories",
                    on_click=lambda: submit(
                        course_activity="대화와 관심사에 맞는 새 학습 코스를 만들어 주세요."
                    ),
                ).props("outline no-caps")
            )
            for label, control in (
                ("건너뛰기", "skip"),
                ("다른 주제로", "change_topic"),
                ("이어서 학습", "resume"),
                ("입력한 내용으로 판단 수정 요청", "correct"),
            ):
                controls.append(
                    ui.button(label, on_click=lambda _, action=control: submit(action)).props(
                        "outline no-caps"
                    )
                )
    composer.move(target_index=-1)


def message_body(message, preferences):
    """Avoid repeating the same quote in prose and its source panel; keep stored text intact."""
    text = present_message(message, preferences)
    if message.role == "assistant" and message.teaching.get("method") == "gemini_term_help":
        if text.startswith("AI가 쉽게 풀어드릴게요."):
            text = "컬처브릿지가 쉽게 풀어드릴게요." + text.removeprefix("AI가 쉽게 풀어드릴게요.")
        text = text.replace(
            "\n\nGemini가 설명한 일반적인 뜻이에요. 공식 사전 뜻풀이는 아니에요.", "", 1
        )
    if message.role == "assistant" and message.kind != "dictionary":
        legacy_footer = (
            "\n\n현재 자료와 요청은 유지했어요. "
            "AI 연결이 복구되면 ‘이어서 진행해 주세요’로 계속할 수 있어요."
        )
        if text.endswith(legacy_footer) and not any(
            legacy_footer.strip() in citation.get("quote", "") for citation in message.citations
        ):
            text = text.removesuffix(legacy_footer)
        for citation in message.citations:
            quote = citation.get("quote", "")
            if quote:
                text = text.replace("\n\n공식 원문: " + quote, "", 1)
    return (
        learner_text(text, quotes=[c.get("quote", "") for c in message.citations])
        if message.role == "assistant" and message.kind != "dictionary"
        else text
    )


def display_notice(text):
    return service_text(text)


def explanation_glossary(message):
    """Reuse reading aids without modifying learner text, official quotes or stored replies."""
    if (
        message.role != "assistant"
        or message.kind == "dictionary"
        or message.teaching.get("mode") != "explain"
    ):
        return {}
    from culturebridge.services.lesson_service import GLOSSARY

    explanation = message.text.partition("\n\n공식 원문:")[0]
    return dict([(term, meaning) for term, meaning in GLOSSARY.items() if term in explanation][:5])


def control_text(control, draft):
    """Progress controls must not accidentally transmit an unfinished draft."""
    return draft.strip() if control in {"message", "correct", "change_topic"} else ""
