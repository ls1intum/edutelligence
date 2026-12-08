import math
from typing import Any, Callable, Dict, Literal, Optional, Sequence, Type, Union

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict

from iris.common.logging_config import get_logger
from iris.common.pyris_message import PyrisMessage
from iris.common.token_usage_dto import TokenUsageDTO
from iris.llm.completion_arguments import CompletionArguments
from iris.llm.errors import IncompleteModelResponse
from iris.llm.external.logos_decision import LogosDecisionModel
from iris.llm.external.model import (
    ChatModel,
    CompletionModel,
    EmbeddingModel,
    LanguageModel,
)
from iris.llm.llm_manager import LlmManager
from iris.llm.request_handler.request_handler_interface import RequestHandler

logger = get_logger(__name__)


def apply_model_costs(token_usage: TokenUsageDTO, llm: ChatModel) -> None:
    """Record the model and the rates that apply to this request's usage."""
    input_multiplier = 1.0
    output_multiplier = 1.0
    threshold = llm.long_context_threshold_tokens
    if threshold is not None and token_usage.num_input_tokens > threshold:
        input_multiplier = llm.long_context_input_cost_multiplier
        output_multiplier = llm.long_context_output_cost_multiplier
    input_rate = llm.cost_per_million_input_token
    cached_rate = llm.cost_per_million_cached_input_token
    cache_write_rate = llm.cost_per_million_cache_write_input_token
    token_usage.model_info = llm.model
    token_usage.cost_per_million_input_token = input_rate * input_multiplier
    token_usage.cost_per_million_cached_input_token = (
        input_rate if cached_rate is None else cached_rate
    ) * input_multiplier
    token_usage.cost_per_million_cache_write_input_token = (
        input_rate if cache_write_rate is None else cache_write_rate
    ) * input_multiplier
    token_usage.cost_per_million_output_token = (
        llm.cost_per_million_output_token * output_multiplier
    )
    # Provider totals include cache discounts and provider-specific charges.
    # The legacy rates above remain available, but never replace that total.
    if token_usage.total_cost_usd is not None:
        return
    if not token_usage.usage_reported:
        return
    counts = (
        token_usage.num_input_tokens
        - token_usage.num_cached_input_tokens
        - token_usage.num_cache_write_input_tokens,
        token_usage.num_cached_input_tokens,
        token_usage.num_cache_write_input_tokens,
        token_usage.num_output_tokens,
    )
    rates = (
        llm.cost_per_million_input_token_usd,
        llm.cost_per_million_cached_input_token_usd,
        llm.cost_per_million_cache_write_input_token_usd,
        llm.cost_per_million_output_token_usd,
    )
    if not any(rate is not None for rate in rates) or any(
        count < 0 for count in counts
    ):
        return
    multipliers = (
        input_multiplier,
        input_multiplier,
        input_multiplier,
        output_multiplier,
    )
    total = 0.0
    for count, rate, multiplier in zip(counts, rates, multipliers):
        if count == 0:
            continue
        if rate is None or not math.isfinite(rate) or rate < 0:
            return
        total += count * rate * multiplier / 1_000_000
    if math.isfinite(total) and total >= 0:
        token_usage.total_cost_usd = total


class LlmRequestHandler(RequestHandler):
    """Request handler that selects the first model with a matching id."""

    model_id: str
    llm_manager: LlmManager | None = None
    model_config = ConfigDict(arbitrary_types_allowed=True)

    def __init__(
        self,
        model_id: str,
    ) -> None:
        super().__init__(
            model_id=model_id,
            llm_manager=None,
        )
        self.model_id = model_id
        self.llm_manager = LlmManager()

    def complete(self, prompt: str, arguments: CompletionArguments) -> str:
        llm = self._select_model(CompletionModel)
        return llm.complete(prompt, arguments)

    def chat(
        self,
        messages: list[PyrisMessage],
        arguments: CompletionArguments,
        tools: Optional[
            Sequence[Union[Dict[str, Any], Type[BaseModel], Callable, BaseTool]]
        ],
    ) -> PyrisMessage:
        llm = self._select_model(ChatModel)
        try:
            message = llm.chat(messages, arguments, tools)
        except IncompleteModelResponse as error:
            if error.token_usage is not None:
                apply_model_costs(error.token_usage, llm)
            raise
        apply_model_costs(message.token_usage, llm)
        return message

    def embed(self, text: str) -> list[float]:
        llm = self._select_model(EmbeddingModel)
        return llm.embed(text)

    def decide(self, state: str, question: str) -> tuple[float, TokenUsageDTO]:
        """Return the probability that the answer to the question about the state is yes."""
        return self._select_model(LogosDecisionModel).decide(state, question)

    def decide_many(
        self, state: str, questions: dict[str, str]
    ) -> tuple[dict[str, float], TokenUsageDTO]:
        return self._select_model(LogosDecisionModel).decide_many(state, questions)

    def split_text_semantically(
        self,
        text: str,
        breakpoint_threshold_type: Literal[
            "percentile", "standard_deviation", "interquartile", "gradient"
        ] = "gradient",
        breakpoint_threshold_amount: float = 95.0,
        min_chunk_size: int = 512,
    ):
        llm = self._select_model(EmbeddingModel)

        return llm.split_text_semantically(
            text,
            breakpoint_threshold_type,
            breakpoint_threshold_amount,
            min_chunk_size,
        )

    def _select_model(self, type_filter: type) -> LanguageModel:
        """Select the first model that matches the requested id"""
        # Get all LLMs from the manager
        all_llms = self.llm_manager.entries

        # Filter LLMs by type and id
        matching_llms = [
            llm
            for llm in all_llms
            if isinstance(llm, type_filter) and llm.id == self.model_id
        ]

        if not matching_llms:
            raise ValueError(f"No {type_filter.__name__} found with id {self.model_id}")

        # Select the first matching LLM
        llm = matching_llms[0]

        logger.debug("Selected model | id=%s", llm.id)
        return llm

    def bind_tools(
        self,
        tools: Sequence[Union[Dict[str, Any], Type[BaseModel], Callable, BaseTool]],
    ) -> LanguageModel:
        """Bind the provided tools to the selected ChatModel.

        Args:
            tools: A sequence of tools to bind. Can be one of:
                - Dict[str, Any]: Tool configuration dictionary
                - Type[BaseModel]: Pydantic model class
                - Callable: Function to be used as a tool
                - BaseTool: LangChain tool instance

        Returns:
            LanguageModel: The selected chat model with tools bound

        Raises:
            ValueError: If tools sequence is empty or contains unsupported tool types
            TypeError: If selected model doesn't support tool binding
        """
        if not tools:
            raise ValueError("Tools sequence cannot be empty")

        llm = self._select_model(ChatModel)
        if not hasattr(llm, "bind_tools"):
            raise TypeError(f"Selected model {llm.id} doesn't support tool binding")

        llm.bind_tools(tools)
        return llm
