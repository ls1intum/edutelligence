import os
from types import SimpleNamespace

import pytest

from iris.pipeline.chat.chat_pipeline import ChatPipeline
from iris.pipeline.prompts.environment import prompt_environment

TEMPLATE_DIR = os.path.join(
    os.path.dirname(__file__),
    "..",
    "src",
    "iris",
    "pipeline",
    "prompts",
    "templates",
)

CHAT_MODES = [
    "PROGRAMMING_EXERCISE_CHAT",
    "LECTURE_CHAT",
    "COURSE_CHAT",
    "TEXT_EXERCISE_CHAT",
]
HEADING = "# Reply discipline"


def _render(
    chat_mode: str,
    local_model: bool,
    custom_instructions: str = "",
    template_dir: str = TEMPLATE_DIR,
) -> str:
    template = prompt_environment(template_dir).get_template("chat_system_prompt.j2")
    return template.render(
        {
            "user_language": "en",
            "course_name": "Test Course",
            "chat_mode": chat_mode,
            "support_level": "moderate",
            "allow_lecture_tool": False,
            "allow_faq_tool": False,
            "has_exercises": False,
            "custom_instructions": custom_instructions,
            "lecture_name": None,
            "exercise_id": None,
            "exercise_title": "",
            "problem_statement": "",
            "programming_language": "",
            "local_model": local_model,
        }
    )


@pytest.mark.parametrize("chat_mode", CHAT_MODES)
def test_local_model_gets_short_answer_and_evidence_rules(chat_mode):
    rendered = _render(chat_mode, local_model=True)
    assert HEADING in rendered
    assert "Write at most 70 words" in rendered
    assert "Evidence rule" in rendered
    assert "Never guess what it contains." in rendered


@pytest.mark.parametrize("chat_mode", CHAT_MODES)
def test_cloud_model_prompt_is_unchanged(chat_mode):
    rendered = _render(chat_mode, local_model=False)
    assert HEADING not in rendered
    assert "Evidence rule" not in rendered


def test_cloud_prompt_equals_the_template_without_the_block(tmp_path):
    """The cloud prompt is byte-identical to a template that has no block at all."""
    source = open(
        os.path.join(TEMPLATE_DIR, "chat_system_prompt.j2"), encoding="utf-8"
    ).read()
    start = source.index("{% if local_model %}")
    end = source.index("{% endif -%}", start) + len("{% endif -%}")
    # The pre-change template continues directly with the custom instructions tag.
    without_block = source[:start] + source[end:].lstrip("\n")
    (tmp_path / "chat_system_prompt.j2").write_text(without_block, encoding="utf-8")
    for chat_mode in CHAT_MODES:
        for custom in ("", "Keep it short."):
            assert _render(chat_mode, False, custom) == _render(
                chat_mode, False, custom, template_dir=str(tmp_path)
            )


def test_instructor_custom_instructions_keep_the_last_word():
    rendered = _render(
        "COURSE_CHAT", local_model=True, custom_instructions="Answer in detail."
    )
    assert rendered.index(HEADING) < rendered.index("Answer in detail.")


@pytest.mark.parametrize("local", [True, False])
def test_chat_pipeline_passes_the_model_selection_to_the_prompt(local):
    pipeline = ChatPipeline.__new__(ChatPipeline)
    pipeline.chat_mode = "COURSE_CHAT"
    pipeline.system_prompt_template = prompt_environment(TEMPLATE_DIR).get_template(
        "chat_system_prompt.j2"
    )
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
    rendered = pipeline.build_system_message(state)
    assert (HEADING in rendered) is local
