import time
from concurrent.futures import Future
from threading import Lock
from typing import Any, Optional

import requests
from sentry_sdk import capture_exception, capture_message

from iris.common.callback_token import (
    CallbackToken,
    hash_run_id,
    register_legacy_run_token,
)
from iris.common.logging_config import get_logger
from iris.common.token_usage_dto import TokenUsageDTO
from iris.domain.autonomous_tutor.autonomous_tutor_pipeline_status_update_dto import (
    AutonomousTutorPipelineStatusUpdateDTO,
)
from iris.domain.communication.communication_tutor_suggestion_status_update_dto import (
    TutorSuggestionStatusUpdateDTO,
)
from iris.domain.status.activity_dto import ActivityDTO
from iris.domain.status.chat_status_update_dto import ChatStatusUpdateDTO
from iris.domain.status.command_dto import CommandDTO
from iris.domain.status.command_result_dto import CommandResultDTO
from iris.domain.status.competency_extraction_status_update_dto import (
    CompetencyExtractionStatusUpdateDTO,
)
from iris.domain.status.global_search_status_update_dto import (
    GlobalSearchStatusUpdateDTO,
)
from iris.domain.status.inconsistency_check_status_update_dto import (
    InconsistencyCheckStatusUpdateDTO,
)
from iris.domain.status.rewriting_status_update_dto import (
    RewritingStatusUpdateDTO,
)
from iris.domain.status.run_state_dto import RunStateEnum, StatusErrorDTO
from iris.domain.status.status_update_dto import StatusUpdateDTO
from iris.domain.status.struggle_intervention_status_update_dto import (
    StruggleInterventionStatusUpdateDTO,
)
from iris.tracing import TracedThreadPoolExecutor

logger = get_logger(__name__)

# How long to wait for Artemis to carry out a command on the client and reply. Must exceed the
# Artemis-side client-ack timeout (5s) plus the HTTP round trip, so a slow client surfaces as
# "not applied" rather than a transport error. Lower this only after Artemis' own timeout has been
# lowered and deployed — the other order makes Iris give up while an answer is still on its way.
COMMAND_TIMEOUT_SECONDS = 10


class StatusCallback:
    """A callback class for sending run-state status updates to Artemis."""

    api_url: str = "api/iris/internal/pipelines"

    # Result-like payload fields that describe a single RUNNING update and must
    # NOT leak into later heartbeats or the terminal send. ``result`` carries
    # e.g. transcription checkpoint JSON; ``display_page_numbers`` is attached
    # only to the send that produced it. ``stage``/``stage_sources`` (global
    # search) name the pipeline phase THIS update crossed into — without
    # clearing them, the terminal finish()/fail() send (which does not pass
    # its own stage) still carries the last RUNNING update's stage name (e.g.
    # "generating"), contradicting the FINISHED/FAILED run state it is sent
    # with. Persistent fields (run_state, error, tokens, activities, and
    # identity fields such as the lecture-unit id) are intentionally excluded
    # so they keep accumulating across updates. A name absent from a given
    # status DTO subtype is a harmless no-op (see _clear_transient_result_fields).
    _TRANSIENT_RESULT_FIELDS: tuple[str, ...] = (
        "result",
        "display_page_numbers",
        "stage",
        "stage_sources",
    )

    # Backoff between retries of a delivery-critical frame, in seconds.
    _RETRY_BACKOFF_S: tuple[int, ...] = (1, 2, 4)

    def _send_payload_with_backoff(
        self, payload: dict[str, Any], attempts: int
    ) -> bool:
        """Send a payload, retrying up to ``attempts`` times with backoff.

        A frame Artemis must not lose (the chat answer, a terminal decision) is worth a second and a
        third try; everything else is sent once, because a heartbeat that fails is superseded by the
        next one anyway and retrying it only delays the pipeline.
        """
        for attempt in range(attempts):
            if self._send_status_payload(payload):
                return True
            if attempt < attempts - 1:
                time.sleep(
                    self._RETRY_BACKOFF_S[min(attempt, len(self._RETRY_BACKOFF_S) - 1)]
                )
        return False

    def __init__(
        self,
        url: str,
        run_id: str,
        status: StatusUpdateDTO,
        *,
        auth_token: CallbackToken,
    ):
        self.url = url
        # Identifies the run in logs and error reports. An Artemis that sends no run id uses the
        # token as run id; its hash stands in for it here.
        self.run_id = run_id
        if run_id == auth_token.reveal():
            register_legacy_run_token(run_id)
            self.run_id = hash_run_id(run_id)
        # The credential for this run's callbacks; only ever sent as the Authorization header.
        self._auth_token = auth_token
        self.status = status
        self._terminal_sent = False
        self._running_update_executor: Optional[TracedThreadPoolExecutor] = None
        self._running_update_futures: list[Future] = []
        self._running_update_lock = Lock()

    def _serialize_status(self) -> dict[str, Any]:
        """Serialize the current status for the Artemis wire format."""
        return self.status.model_dump(by_alias=True)

    def _post_status_payload(
        self, payload: dict[str, Any], timeout: int = 200
    ) -> requests.Response:
        """Send a pre-serialized status payload to Artemis."""
        return requests.post(
            self.url,
            headers={
                "Content-Type": "application/json",
                "Authorization": self._auth_token.authorization_header(),
            },
            json=payload,
            timeout=timeout,
        )

    def _send_status_payload(
        self, payload: dict[str, Any], *, async_running_update: bool = False
    ) -> bool:
        """Send a status payload and log timing for every attempted POST."""
        post_start = time.perf_counter()
        try:
            resp = self._post_status_payload(payload)
            logger.info(
                "Status callback to %s returned %d | duration_ms=%.0f",
                self.url,
                resp.status_code,
                (time.perf_counter() - post_start) * 1000,
            )
            resp.raise_for_status()
            return True
        except requests.exceptions.RequestException as e:
            duration_ms = (time.perf_counter() - post_start) * 1000
            if async_running_update:
                logger.warning(
                    "Async status update failed: %s | duration_ms=%.0f",
                    e,
                    duration_ms,
                )
            else:
                logger.error(
                    "Error sending status update: %s | duration_ms=%.0f",
                    e,
                    duration_ms,
                )
                capture_exception(e)
            return False

    def _get_running_update_executor(self) -> TracedThreadPoolExecutor:
        """Create the FIFO async sender lazily for running updates."""
        with self._running_update_lock:
            return self._get_running_update_executor_locked()

    def _get_running_update_executor_locked(self) -> TracedThreadPoolExecutor:
        """Create the FIFO async sender while holding the update lock."""
        if self._running_update_executor is None:
            self._running_update_executor = TracedThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="StatusCallback",
            )
        return self._running_update_executor

    def _shutdown_running_update_executor(self) -> None:
        """Stop the async running-update executor after terminal delivery."""
        with self._running_update_lock:
            executor = self._running_update_executor
            self._running_update_executor = None
        if executor is not None:
            executor.shutdown(wait=False)

    def _mark_terminal_sent(self) -> None:
        with self._running_update_lock:
            self._terminal_sent = True

    def _enqueue_running_update(self, payload: Optional[dict[str, Any]] = None) -> None:
        """Queue a running status update without blocking the pipeline."""
        queued_payload = payload if payload is not None else self._serialize_status()
        with self._running_update_lock:
            if self._terminal_sent:
                # Expected race: a tracker emit paused between snapshot and enqueue
                # can land after the terminal send; the authoritative snapshot on
                # the terminal payload already superseded it (spec guard c).
                logger.debug("Dropping async status update after terminal send")
                return
            future = self._get_running_update_executor_locked().submit(
                self._send_status_payload,
                queued_payload,
                async_running_update=True,
            )
            self._running_update_futures.append(future)

    def _drain_running_updates(self) -> None:
        """Wait for all queued running updates before sync sends."""
        while True:
            with self._running_update_lock:
                futures = self._running_update_futures
                self._running_update_futures = []
            if not futures:
                return
            for future in futures:
                try:
                    future.result()
                except Exception as e:  # pragma: no cover - worker logs expected errors
                    logger.warning("Async status update failed: %s", e)

    def on_status_update(self) -> bool:
        """Send the current status to the Artemis API."""
        return self._send_status_payload(self._serialize_status())

    def update(self, **fields) -> bool:
        """Synchronously post a RUNNING status update."""
        if self._terminal_sent:
            self._reject_after_terminal("update")
            return False
        self.status.run_state = RunStateEnum.RUNNING
        self.status.error = None
        self._apply_fields(fields)
        self._drain_running_updates()
        success = self.on_status_update()
        # Only clear transient fields once the update was actually delivered.
        # If the POST failed, keep them so the payload is retried on the next
        # update instead of being silently dropped.
        if success:
            self._clear_transient_result_fields()
        return success

    def _clear_transient_result_fields(self) -> None:
        """Reset transient result-like fields on the reusable status DTO.

        Called after a successful non-terminal update so a per-update payload
        (e.g. a transcription checkpoint) is not re-sent by every later
        heartbeat or by the terminal ``finish``.
        """
        status_fields = type(self.status).model_fields
        for name in self._TRANSIENT_RESULT_FIELDS:
            field = status_fields.get(name)
            if field is not None:
                setattr(
                    self.status,
                    name,
                    field.get_default(call_default_factory=True),
                )

    def finish(self, **fields) -> bool:
        """Synchronously post a FINISHED terminal status update."""
        if self._terminal_sent:
            self._reject_after_terminal("finish")
            return False
        self.status.run_state = RunStateEnum.FINISHED
        self.status.error = None
        self._apply_fields(fields)
        self._mark_terminal_sent()
        self._drain_running_updates()
        try:
            return self.on_status_update()
        finally:
            self._shutdown_running_update_executor()

    def fail(
        self,
        message=None,
        code=None,
        tokens: Optional[list[TokenUsageDTO]] = None,
        **fields,
    ) -> bool:
        """Synchronously post a FAILED terminal status update."""
        if self._terminal_sent:
            self._reject_after_terminal("fail")
            return False
        self.status.run_state = RunStateEnum.FAILED
        self.status.error = StatusErrorDTO(message=message, code=code)
        if tokens is not None:
            self.status.tokens = tokens
        self._apply_fields(fields)
        self._mark_terminal_sent()
        self._drain_running_updates()
        try:
            success = self.on_status_update()
        finally:
            self._shutdown_running_update_executor()
        exception = fields.get("exception")
        if exception:
            capture_exception(exception)
        elif message:
            capture_message(f"Error occurred in job {self.run_id}: {message}")
        return success

    def _apply_fields(self, fields: dict[str, Any]) -> None:
        for field, value in fields.items():
            if field in type(self.status).model_fields:
                setattr(self.status, field, value)

    def _reject_after_terminal(self, operation: str) -> None:
        message = (
            f"Rejected status {operation} for run {self.run_id} after terminal update"
        )
        logger.warning(message)
        capture_message(message)

    def execute_command(self, command: CommandDTO) -> CommandResultDTO:
        """Synchronously ask Artemis to carry out a command on the client (e.g. a point-out) and
        return whether it was applied.

        Blocks until Artemis has driven the client and replied, so the agent tool learns the real
        outcome before formulating its answer. Any transport failure or timeout is treated as
        "not applied" so the pipeline never hangs on a command.

        Args:
            command: The command Artemis should carry out.

        Returns:
            The result reported by Artemis (``applied``).
        """
        # The command endpoint is the sibling of the status endpoint (…/runs/{runId}/command).
        # Guard the derivation so a callback URL that unexpectedly lacks "/status" surfaces as
        # "not applied" instead of silently POSTing to a wrong URL.
        if "/status" not in self.url:
            logger.warning(
                "Cannot derive command URL from callback URL without a '/status' suffix; "
                "treating the command as not applied."
            )
            return CommandResultDTO(applied=False)
        command_url = self.url.rsplit("/status", 1)[0] + "/command"
        try:
            resp = requests.post(
                command_url,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": self._auth_token.authorization_header(),
                },
                json=command.model_dump(by_alias=True, exclude_none=True),
                timeout=COMMAND_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            return CommandResultDTO.model_validate(resp.json())
        except Exception as e:
            # Refused connection, read timeout, error status, unparseable body: all mean the command
            # did not happen, and the agent is told that rather than the pipeline breaking over it.
            # All are reported, because none is an ordinary result — Artemis' client-ack timeout sits
            # below ours, so a command the client ignored arrives as a valid ``applied: false`` and
            # never reaches this handler. Anything that does means the call itself went wrong.
            logger.warning("Iris command could not be executed by Artemis: %s", e)
            capture_exception(e)
            return CommandResultDTO(applied=False)


class ChatRunCallback(StatusCallback):
    """Chat status callback with delivery-critical answer handling."""

    # Number of attempts (with backoff) used for delivery-critical sends: the
    # answer-bearing ``send_result`` and any terminal send that still carries a
    # previously undelivered answer forward.
    _DELIVERY_RETRY_ATTEMPTS = 3

    def __init__(
        self,
        run_id: str,
        base_url: str,
        initial_state_unused_removed=None,
        *,
        auth_token: CallbackToken,
        **_kwargs,
    ):
        del initial_state_unused_removed
        url = f"{base_url}/{self.api_url}/chat/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            ChatStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )
        self._undelivered_result_fields: Optional[dict[str, Any]] = None
        # Usage already handed to Artemis. Callers pass their whole running token list on
        # every send, but Artemis adds each send's tokens to the trace, so each usage
        # object must be delivered exactly once.
        self._delivered_tokens: list[TokenUsageDTO] = []
        # Ids of the steps already saved on an earlier assistant message of this run.
        self._activity_ids_on_messages: set[str] = set()

    def _new_message_activities(
        self, activities: list[ActivityDTO]
    ) -> list[ActivityDTO]:
        """The steps of a run snapshot that no earlier message of this run shows yet."""
        return [
            item for item in activities if item.id not in self._activity_ids_on_messages
        ]

    def _mark_on_message(self, activities: list[ActivityDTO]) -> None:
        self._activity_ids_on_messages.update(item.id for item in activities)

    def activity_snapshot(self, activities: list[ActivityDTO], seq: int) -> None:
        payload = self._payload(
            run_state=RunStateEnum.RUNNING,
            activities=activities,
            activity_seq=seq,
        )
        self._enqueue_running_update(payload)

    def send_result(
        self,
        final_result,
        tokens=None,
        activities=None,
        activity_seq=None,
        suggested_context=None,
        solution_offer=None,
        solution_choice=None,
        solution_request=None,
    ) -> bool:
        fields = {
            "result": final_result,
            "final": True,
            "tokens": tokens or [],
        }
        if activities is not None:
            fields["activities"] = activities
            # Marked at once: an answer that fails here is carried by the terminal send.
            message_activities = self._new_message_activities(activities)
            fields["message_activities"] = message_activities
            self._mark_on_message(message_activities)
        if activity_seq is not None:
            fields["activity_seq"] = activity_seq
        if suggested_context is not None:
            fields["suggested_context"] = suggested_context
        if solution_offer is not None:
            fields["solution_offer"] = solution_offer
        if solution_choice is not None:
            fields["solution_choice"] = solution_choice
        if solution_request is not None:
            fields["solution_request"] = solution_request

        success = self._send_chat_fields(fields, attempts=self._DELIVERY_RETRY_ATTEMPTS)
        if not success:
            self._undelivered_result_fields = fields
        return success

    def send_intermediate(
        self,
        text,
        activities: Optional[list[ActivityDTO]] = None,
    ) -> bool:
        """Synchronously post a non-critical intermediate assistant message.

        ``activities`` is the run's step snapshot when the message was written. The steps
        that no earlier message of the run shows go along with it, so Artemis saves them on
        this message and the chat shows them between the previous message and this one.
        They count as shown even when the POST fails: without a reply Pyris cannot tell
        whether Artemis saved the message, and sending them again could show them twice.
        """
        if self._terminal_sent:
            self._reject_after_terminal("send_intermediate")
            return False

        fields: dict[str, Any] = {
            "result": text,
            "final": False,
        }
        message_activities = None
        if activities is not None:
            message_activities = self._new_message_activities(activities)
            fields["message_activities"] = message_activities

        payload = self._payload(run_state=RunStateEnum.RUNNING, **fields)
        self._drain_running_updates()
        if message_activities:
            self._mark_on_message(message_activities)
        return self._send_status_payload(payload)

    def send_suggestions(self, suggestions, session_title=None) -> bool:
        fields: dict[str, Any] = {"suggestions": suggestions}
        if session_title is not None:
            fields["session_title"] = session_title
        return self._send_chat_fields(fields)

    def finish(
        self,
        session_title=None,
        tokens=None,
        activities=None,
        activity_seq=None,
        compaction=None,
    ) -> bool:
        fields: dict[str, Any] = {}
        if session_title is not None:
            fields["session_title"] = session_title
        if tokens is not None:
            fields["tokens"] = tokens
        if activities is not None:
            fields["activities"] = activities
        if activity_seq is not None:
            fields["activity_seq"] = activity_seq
        if compaction is not None:
            fields["compaction"] = compaction
        return self._send_chat_fields(fields, run_state=RunStateEnum.FINISHED)

    def fail(
        self,
        message=None,
        code=None,
        tokens=None,
        session_title=None,
        activities=None,
        activity_seq=None,
        exception=None,
        compaction=None,
    ) -> bool:
        fields: dict[str, Any] = {}
        if tokens is not None:
            fields["tokens"] = tokens
        if session_title is not None:
            fields["session_title"] = session_title
        if compaction is not None:
            fields["compaction"] = compaction
        if activities is not None:
            fields["activities"] = activities
        if activity_seq is not None:
            fields["activity_seq"] = activity_seq
        success = self._send_chat_fields(
            fields,
            run_state=RunStateEnum.FAILED,
            error=StatusErrorDTO(message=message, code=code),
        )
        if exception:
            capture_exception(exception)
        elif message:
            capture_message(f"Error occurred in job {self.run_id}: {message}")
        return success

    def _send_chat_fields(
        self,
        fields: dict[str, Any],
        run_state: RunStateEnum = RunStateEnum.RUNNING,
        error: Optional[StatusErrorDTO] = None,
        attempts: int = 1,
    ) -> bool:
        if self._terminal_sent:
            self._reject_after_terminal(run_state.value.lower())
            return False

        fields, carried_result = self._merge_undelivered_result(fields)
        new_tokens: list[TokenUsageDTO] = []
        if "tokens" in fields:
            new_tokens = self._undelivered_tokens(fields["tokens"])
            fields = {**fields, "tokens": new_tokens}

        # A terminal send is the LAST chance to deliver an answer that a prior
        # send_result() failed to hand off. Give it the same retry/backoff so a
        # transient failure there does not drop the delivery-critical answer.
        # Terminal sends without a carried result stay single-shot to avoid
        # slowing the common (already-delivered) path.
        if carried_result and run_state != RunStateEnum.RUNNING:
            attempts = max(attempts, self._DELIVERY_RETRY_ATTEMPTS)

        payload = self._payload(run_state=run_state, error=error, **fields)

        terminal_send = run_state != RunStateEnum.RUNNING
        if terminal_send:
            self._mark_terminal_sent()
        self._drain_running_updates()

        try:
            for attempt in range(attempts):
                if self._send_status_payload(payload):
                    if carried_result:
                        self._undelivered_result_fields = None
                    self._delivered_tokens.extend(new_tokens)
                    return True
                if attempt < attempts - 1:
                    time.sleep((1, 2, 4)[attempt])
            return False
        finally:
            if terminal_send:
                self._shutdown_running_update_executor()

    def _undelivered_tokens(
        self, tokens: Optional[list[TokenUsageDTO]]
    ) -> list[TokenUsageDTO]:
        return [
            token
            for token in tokens or []
            if not any(token is delivered for delivered in self._delivered_tokens)
        ]

    def _merge_undelivered_result(
        self, fields: dict[str, Any]
    ) -> tuple[dict[str, Any], bool]:
        if self._undelivered_result_fields is None:
            return fields, False
        return {**self._undelivered_result_fields, **fields}, True

    @staticmethod
    def _payload(
        run_state: RunStateEnum,
        error: Optional[StatusErrorDTO] = None,
        **fields,
    ) -> dict[str, Any]:
        return ChatStatusUpdateDTO(
            run_state=run_state,
            error=error,
            **fields,
        ).model_dump(by_alias=True)


class CompetencyExtractionCallback(StatusCallback):
    """Status callback for competency extraction pipelines."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/competency-extraction/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            CompetencyExtractionStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class RewritingCallback(StatusCallback):
    """Status callback for rewriting pipelines."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/rewriting/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            RewritingStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class InconsistencyCheckCallback(StatusCallback):
    """Status callback for inconsistency check pipelines."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/inconsistency-check/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            InconsistencyCheckStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class TutorSuggestionCallback(StatusCallback):
    """Status callback for tutor suggestion pipelines."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/tutor-suggestion/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            TutorSuggestionStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class GlobalSearchCallback(StatusCallback):
    """Status callback for the global search pipeline."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/global-search/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            GlobalSearchStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class AutonomousTutorCallback(StatusCallback):
    """Status callback for autonomous tutor pipeline."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/autonomous-tutor/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            AutonomousTutorPipelineStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )


class StruggleInterventionCallback(StatusCallback):
    """Status callback for the proactive struggle-intervention pipeline."""

    def __init__(self, run_id: str, base_url: str, *, auth_token: CallbackToken):
        url = f"{base_url}/{self.api_url}/struggle-intervention/runs/{run_id}/status"
        super().__init__(
            url,
            run_id,
            StruggleInterventionStatusUpdateDTO(run_state=RunStateEnum.RUNNING),
            auth_token=auth_token,
        )
        self._trailing_finish_seen = False

    # Attempts (with backoff) for the terminal frame, matching the chat callback's
    # delivery-critical sends.
    _TERMINAL_RETRY_ATTEMPTS = 3

    def on_status_update(self) -> bool:
        """Post the current status, retrying the terminal frame.

        The terminal frame is the only thing Artemis ever learns about this run: it carries the
        decision, and it is what completes the student's in-flight request. ``finish`` marks the
        run terminal before it posts and this callback absorbs the pipeline's trailing finish, so
        nothing behind it would try again. One 5xx or one restart landing on this POST would drop
        the hint and leave the client waiting for its own timeout.
        """
        if not self._terminal_sent:
            return super().on_status_update()
        return self._send_payload_with_backoff(
            self._serialize_status(), self._TERMINAL_RETRY_ATTEMPTS
        )

    def _reject_after_terminal(self, operation: str) -> None:
        """Absorb the one trailing finish this pipeline's shape produces.

        post_agent_hook owns the terminal frame here: it finishes the decision itself, or fails
        a help request that came back unusable. AbstractAgentPipeline then closes every run with
        a finish of its own, which arrives after that and is rejected. It is structural, not an
        anomaly, so it must not reach Sentry on every single run. Exactly one is absorbed; a
        second one, and every rejected fail or update, stays an anomaly and is reported.
        """
        if operation == "finish" and not self._trailing_finish_seen:
            self._trailing_finish_seen = True
            logger.debug(
                "Absorbed the trailing finish for run %s; the pipeline had already sent its "
                "terminal frame",
                self.run_id,
            )
            return
        super()._reject_after_terminal(operation)
