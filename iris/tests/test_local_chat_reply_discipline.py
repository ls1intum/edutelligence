from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from iris.pipeline.chat.chat_pipeline import ChatPipeline


@pytest.mark.parametrize("local", [True, False])
def test_chat_pipeline_passes_the_model_selection_to_the_prompt(local):
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline.chat_mode = "COURSE_CHAT"
    pipeline.system_prompt_template = MagicMock()
    dto = SimpleNamespace(
        programming_exercise=None,
        text_exercise=None,
        settings=None,
        user=SimpleNamespace(lang_key="en"),
        custom_instructions="",
        course=SimpleNamespace(name="Test Course", exercises=[]),
        lecture=None,
    )
    state = SimpleNamespace(
        dto=dto,
        local=local,
        allow_lecture_tool=False,
        allow_faq_tool=False,
        lecture_contexts=None,
    )

    pipeline.build_system_message(state)

    template_context = pipeline.system_prompt_template.render.call_args.args[0]
    assert template_context["local_model"] is local
