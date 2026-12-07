import iris.pipeline.pipeline  # noqa: F401

# isort: skip_file
# pylint: skip-file

import copy
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from iris.config import Settings, settings as iris_settings  # noqa: E402
from iris.domain.status.suggested_context_dto import SuggestedContextDTO  # noqa: E402
from iris.llm import EMERGENCY_MAX_TOKENS  # noqa: E402
from iris.pipeline.chat.chat_pipeline import (  # noqa: E402
    ChatPipeline,
    _guide_problem_statement,
)
from iris.pipeline.chat.iris_chat_mode import IrisChatMode  # noqa: E402


def _make_dto():
    return SimpleNamespace(
        chat_history=[],
        solution_choice_enabled=True,
        answered_offer=None,
        solution_choice=None,
        explains_solution=False,
        solution_arm="OFFER",
        user=SimpleNamespace(id=1, lang_key="en"),
        course=SimpleNamespace(
            id=7,
            name="Test Course",
            competencies=[],
            exercises=[
                SimpleNamespace(id=4, problem_statement="Implement the strategy."),
                SimpleNamespace(id=5, problem_statement="Implement the observer."),
            ],
            student_analytics_dashboard_enabled=False,
        ),
        lecture=None,
        programming_exercise=SimpleNamespace(
            title="Exercise",
            problem_statement="Implement the exercise.",
            programming_language="Python",
        ),
        text_exercise=None,
        settings=None,
        session_title=None,
        metrics=None,
        context=None,
        custom_instructions="",
        text_exercise_submission="",
    )


def _make_pipeline(chat_mode: IrisChatMode) -> ChatPipeline:
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline.chat_mode = chat_mode
    pipeline.event = None

    title_pipeline = MagicMock(return_value="UPDATE: Fancy Title")
    title_pipeline.tokens = None
    pipeline.session_title_pipeline = title_pipeline

    citation_pipeline = MagicMock()
    citation_pipeline.tokens = []
    pipeline.citation_pipeline = citation_pipeline

    suggestion_pipeline = MagicMock(return_value=["suggestion 1"])
    suggestion_pipeline.tokens = None
    pipeline.suggestion_pipeline = suggestion_pipeline

    pipeline.mcq_pipeline = MagicMock()

    pipeline.prepare_state = lambda state: None
    pipeline.build_system_message = lambda state: "system prompt"
    pipeline.build_turn_context_message = lambda state: "turn context"
    pipeline.get_tools = lambda state: []
    pipeline.pre_agent_hook = lambda state: None

    def execute_agent(state):
        pipeline._captured_state = state
        return "agent answer"

    pipeline.execute_agent = execute_agent
    pipeline.create_tracing_context = lambda dto, variant: None
    pipeline._track_tokens = MagicMock()
    return pipeline


def _make_refinement_pipeline() -> ChatPipeline:
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline.chat_mode = IrisChatMode.EXERCISE
    pipeline.guide_prompt_template = MagicMock()
    pipeline.guide_prompt_template.render.return_value = "guide prompt"
    pipeline._track_tokens = MagicMock()
    return pipeline


def _make_refinement_state(variant):
    return SimpleNamespace(
        dto=_make_dto(),
        variant=variant,
        local=False,
        callback=MagicMock(),
    )


def _make_variant(chat_model_id: str = "chat-model-id"):
    variant = MagicMock()
    variant.id = "default"
    variant.model.return_value = chat_model_id
    return variant


def _run_pipeline(pipeline: ChatPipeline, callback: MagicMock) -> None:
    variant = MagicMock()
    variant.id = "default"
    variant.model.return_value = "some-model-id"
    with (
        patch("iris.pipeline.abstract_agent_pipeline.VectorDatabase"),
        patch("iris.pipeline.abstract_agent_pipeline.LlmRequestHandler"),
        patch(
            "iris.pipeline.abstract_agent_pipeline.get_compaction_settings",
            return_value=None,
        ),
        patch("iris.pipeline.abstract_agent_pipeline.IrisChatModel"),
        patch("iris.pipeline.chat.chat_pipeline.mcq_post_agent_hook"),
    ):
        pipeline(_make_dto(), variant, callback)


def test_refinement_mode_is_not_runtime_configurable():
    assert "exercise_guide_refinement" not in Settings.model_fields
    assert "exercise_guide_refinement_shadow_sample" not in Settings.model_fields


def test_guide_role_configured_uses_guide_model(monkeypatch):
    pipeline = _make_refinement_pipeline()
    variant = _make_variant()
    state = _make_refinement_state(variant)
    captured_model_ids = []

    llm_configuration = copy.deepcopy(iris_settings.llm_configuration)
    llm_configuration["chat_pipeline"]["default"]["guide"] = {
        "local": "guide-local-model-id",
        "cloud": "guide-cloud-model-id",
    }
    monkeypatch.setattr(iris_settings, "llm_configuration", llm_configuration)

    class FakeGuideChain:
        def __or__(self, _other):
            return self

        def invoke(self, _arguments):
            return "Guide rewrite"

    def fake_request_handler(*args, **kwargs):
        captured_model_ids.append(kwargs.get("model_id", args[0] if args else None))
        return MagicMock()

    def fake_chat_model(request_handler, completion_args):
        assert request_handler is not None
        assert completion_args.temperature == 0.5
        assert completion_args.max_tokens == EMERGENCY_MAX_TOKENS
        return SimpleNamespace(tokens=["guide-token"])

    with (
        patch(
            "iris.pipeline.chat.chat_pipeline.ChatPromptTemplate.from_messages",
            return_value=FakeGuideChain(),
        ),
        patch(
            "iris.pipeline.chat.chat_pipeline.LlmRequestHandler",
            side_effect=fake_request_handler,
        ),
        patch(
            "iris.pipeline.chat.chat_pipeline.IrisLangchainChatModel",
            side_effect=fake_chat_model,
        ),
    ):
        guide_response, refined_response = pipeline._run_guide_refinement(
            state, "Original answer"
        )

    assert guide_response == "Guide rewrite"
    assert refined_response == "Guide rewrite"
    assert captured_model_ids == ["guide-cloud-model-id"]
    variant.model.assert_not_called()
    pipeline._track_tokens.assert_called_once_with(state, ["guide-token"])


def test_guide_role_missing_falls_back_to_chat_model_and_logs_once(monkeypatch, caplog):
    pipeline = _make_refinement_pipeline()
    variant = _make_variant()
    state = _make_refinement_state(variant)
    captured_model_ids = []

    llm_configuration = copy.deepcopy(iris_settings.llm_configuration)
    llm_configuration["chat_pipeline"]["default"].pop("guide", None)
    monkeypatch.setattr(iris_settings, "llm_configuration", llm_configuration)

    class FakeGuideChain:
        def __or__(self, _other):
            return self

        def invoke(self, _arguments):
            return "!ok!"

    def fake_request_handler(*args, **kwargs):
        captured_model_ids.append(kwargs.get("model_id", args[0] if args else None))
        return MagicMock()

    with (
        patch(
            "iris.pipeline.chat.chat_pipeline.ChatPromptTemplate.from_messages",
            return_value=FakeGuideChain(),
        ),
        patch(
            "iris.pipeline.chat.chat_pipeline.LlmRequestHandler",
            side_effect=fake_request_handler,
        ),
        patch(
            "iris.pipeline.chat.chat_pipeline.IrisLangchainChatModel",
            return_value=SimpleNamespace(tokens=["guide-token"]),
        ),
        caplog.at_level(logging.INFO),
    ):
        first_response, first_refined = pipeline._run_guide_refinement(
            state, "Original answer"
        )
        second_response, second_refined = pipeline._run_guide_refinement(
            state, "Original answer"
        )

    assert first_response == "!ok!"
    assert first_refined == "Original answer"
    assert second_response == "!ok!"
    assert second_refined == "Original answer"
    assert captured_model_ids == ["chat-model-id", "chat-model-id"]
    variant.model.assert_called_once_with("chat", False)
    messages = [record.getMessage() for record in caplog.records]
    assert messages.count("guide role not configured — falling back to chat model") == 1


@pytest.mark.parametrize(
    ("guide_response", "expected_final_result"),
    [
        ("Please use a smaller hint.", "Please use a smaller hint."),
        ("!ok!", "agent answer"),
    ],
)
def test_blocking_invokes_guide_before_send_result_and_uses_guide_result(
    guide_response, expected_final_result
):
    pipeline = _make_pipeline(IrisChatMode.EXERCISE)
    pipeline._run_guide_refinement = MagicMock(
        return_value=(guide_response, expected_final_result)
    )
    callback = MagicMock()

    order_tracker = MagicMock()
    order_tracker.attach_mock(callback, "callback")
    order_tracker.attach_mock(pipeline._run_guide_refinement, "guide")

    _run_pipeline(pipeline, callback)

    call_names = [name for name, _, _ in order_tracker.mock_calls]
    assert call_names.index("guide") < call_names.index("callback.send_result")
    assert callback.send_result.call_args_list[0].args[0] == expected_final_result
    assert pipeline._captured_state.result == expected_final_result


def test_blocking_failure_delivers_original_without_error_callback():
    pipeline = _make_pipeline(IrisChatMode.EXERCISE)
    pipeline._run_guide_refinement = MagicMock(side_effect=RuntimeError("guide down"))
    callback = MagicMock()

    _run_pipeline(pipeline, callback)

    callback.fail.assert_not_called()
    assert callback.send_result.call_args_list[0].args[0] == "agent answer"
    assert pipeline._captured_state.result == "agent answer"


@pytest.mark.parametrize(
    "chat_mode",
    [IrisChatMode.COURSE, IrisChatMode.LECTURE, IrisChatMode.TEXT_EXERCISE],
)
def test_non_exercise_modes_never_invoke_guide(chat_mode):
    pipeline = _make_pipeline(chat_mode)
    pipeline._run_guide_refinement = MagicMock(
        return_value=("Please use a smaller hint.", "Please use a smaller hint.")
    )
    callback = MagicMock()

    _run_pipeline(pipeline, callback)

    pipeline._run_guide_refinement.assert_not_called()


def _switching_pipeline(chat_mode: IrisChatMode, switch: SuggestedContextDTO):
    """A pipeline whose agent switches the context before it answers."""
    pipeline = _make_pipeline(chat_mode)

    def execute_agent(state):
        pipeline._captured_state = state
        state.pending_context_switch = switch
        return "agent answer"

    pipeline.execute_agent = execute_agent
    pipeline._run_guide_refinement = MagicMock(
        return_value=("Please use a smaller hint.", "Please use a smaller hint.")
    )
    return pipeline


@pytest.mark.parametrize("chat_mode", [IrisChatMode.COURSE, IrisChatMode.LECTURE])
def test_switch_into_a_programming_exercise_invokes_guide(chat_mode):
    pipeline = _switching_pipeline(
        chat_mode, SuggestedContextDTO(mode=IrisChatMode.EXERCISE, entity_id=4)
    )
    callback = MagicMock()

    _run_pipeline(pipeline, callback)

    pipeline._run_guide_refinement.assert_called_once()
    assert callback.send_result.call_args_list[0].args[0] == (
        "Please use a smaller hint."
    )


@pytest.mark.parametrize(
    "switch",
    [
        SuggestedContextDTO(mode=IrisChatMode.COURSE, entity_id=7),
        SuggestedContextDTO(mode=IrisChatMode.LECTURE, entity_id=3),
        SuggestedContextDTO(mode=IrisChatMode.TEXT_EXERCISE, entity_id=6),
    ],
)
def test_switch_away_from_a_programming_exercise_skips_guide(switch):
    pipeline = _switching_pipeline(IrisChatMode.EXERCISE, switch)
    callback = MagicMock()

    _run_pipeline(pipeline, callback)

    pipeline._run_guide_refinement.assert_not_called()
    assert callback.send_result.call_args_list[0].args[0] == "agent answer"


def test_guide_checks_against_the_target_exercise_after_a_switch():
    state = SimpleNamespace(
        dto=_make_dto(),
        pending_context_switch=SuggestedContextDTO(
            mode=IrisChatMode.EXERCISE, entity_id=5
        ),
    )

    assert _guide_problem_statement(state) == "Implement the observer."


def test_guide_checks_against_the_active_exercise_without_a_switch():
    state = SimpleNamespace(dto=_make_dto(), pending_context_switch=None)

    assert _guide_problem_statement(state) == "Implement the exercise."


def test_guide_after_a_switch_into_an_exercise_does_not_stream_a_second_answer():
    """The agent's answer was streamed already, so the guide result comes with the final result."""
    pipeline = _make_refinement_pipeline()
    pipeline.chat_mode = IrisChatMode.COURSE
    pipeline._create_partial_result_sender = MagicMock()
    pipeline._run_guide_refinement = MagicMock(return_value=("!ok!", "agent answer"))
    state = SimpleNamespace(
        dto=_make_dto(),
        result="agent answer",
        pending_context_switch=SuggestedContextDTO(
            mode=IrisChatMode.EXERCISE, entity_id=4
        ),
    )

    assert pipeline._refine_response(state) == "agent answer"

    pipeline._create_partial_result_sender.assert_not_called()
    assert pipeline._run_guide_refinement.call_args.kwargs["stream_handler"] is None
