import os
from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from iris.common.base_url import normalize_base_url


class APIKeyConfig(BaseModel):
    """A key that an Artemis installation presents to use Iris.

    A key can be limited to the Artemis installations it belongs to. The base URL of the
    installation travels in every request (as ``artemisBaseUrl``, ``baseUrl``, the
    ``base_url`` query parameter or the ``X-Artemis-Base-Url`` header), and Iris keeps the
    data of every installation apart by it. Naming the base URLs in ``allowed_base_urls``
    makes Iris answer only requests for those installations with this key.
    """

    # The token is left out of repr and of every serialization of the key: a route that takes the key as
    # a parameter must not hand it to a tracer or a log that records the arguments of the call.
    token: str = Field(repr=False, exclude=True)
    allowed_base_urls: list[str] = Field(
        default_factory=list,
        description=(
            "Base URLs of the Artemis installations that may use this key, for example "
            "https://artemis.example.org. Spellings that differ only in the case of scheme and "
            "host, in a default port or in trailing slashes are the same URL. Empty (the default) "
            "accepts requests for every base URL."
        ),
    )

    @field_validator("allowed_base_urls")
    @classmethod
    def validate_allowed_base_urls(cls, value: list[str]) -> list[str]:
        """Reject an entry that cannot be matched, so a typo does not turn into a key nobody can use."""
        for entry in value:
            if normalize_base_url(entry) is None:
                raise ValueError(
                    f"allowed_base_urls entry {entry!r} is not an http(s) base URL "
                    "without user information, query or fragment"
                )
        return value

    def limits_base_urls(self) -> bool:
        """Whether this key is limited to the base URLs in ``allowed_base_urls``."""
        return bool(self.allowed_base_urls)

    def permits_base_url(self, base_url: str | None) -> bool:
        """Whether a request for ``base_url`` may be answered with this key.

        :param base_url: the base URL the request names, None if it names none
        """
        if not self.limits_base_urls():
            return True
        normalized = normalize_base_url(base_url)
        return normalized is not None and normalized in {
            normalize_base_url(entry) for entry in self.allowed_base_urls
        }


class WeaviateSettings(BaseModel):
    host: str
    port: int
    grpc_port: int
    http_secure: bool = False
    grpc_secure: bool = False
    api_key: Optional[str] = None


class LangfuseSettings(BaseModel):
    """Settings for LangFuse observability integration."""

    enabled: bool = Field(default=False)
    public_key: Optional[str] = Field(default=None)
    secret_key: Optional[str] = Field(default=None)
    host: str = Field(default="https://cloud.langfuse.com")

    @model_validator(mode="after")
    def validate_keys_when_enabled(self):
        """Validate that keys are provided when LangFuse is enabled."""
        if self.enabled and (not self.public_key or not self.secret_key):
            raise ValueError(
                "LangFuse public_key and secret_key are required when enabled=True"
            )
        return self


LlmRoleConfiguration = dict[
    str, dict[str, str] | str
]  # role -> {local/cloud -> model_id} or role -> model_id (for roles like embedding/reranker)
LlmVariantConfiguration = dict[str, LlmRoleConfiguration]  # variant_id -> role config


class TranscriptionSettings(BaseModel):
    """Settings for video transcription pipeline.

    Whisper API configuration (endpoint, key, deployment) is loaded from
    llm_config.yml, not here.  Add an entry with type 'azure_whisper' or
    'openai_whisper' to llm_config.yml and set whisper_model to its id.
    """

    enabled: bool = Field(default=False, description="Enable video transcription")
    temp_dir: str = Field(
        default="/tmp/iris-transcription",  # nosec B108
        description="Directory for temporary video/audio files",
    )
    chunk_duration_seconds: int = Field(
        default=900, description="Audio chunk duration in seconds (default: 15 min)"
    )
    whisper_model: str = Field(
        default="whisper",
        description="Model ID to look up in llm_config.yml",
    )
    whisper_max_workers: int = Field(
        default=2,
        description="Max parallel Whisper API requests per transcription job",
    )
    whisper_request_timeout_seconds: int = Field(
        default=300,
        description="Timeout in seconds for a single Whisper API request",
    )
    whisper_max_retries: int = Field(
        default=6,
        description="Max retry attempts per chunk on transient failures",
    )
    download_timeout_seconds: int = Field(
        default=3600,
        description="Timeout for video download via FFmpeg (default: 1 hour)",
    )
    extract_audio_timeout_seconds: int = Field(
        default=600,
        description="Timeout for audio extraction via FFmpeg (default: 10 min)",
    )
    youtube_max_duration_seconds: int = Field(
        default=21600,
        description="Max YouTube video duration in seconds (default: 6 hours). "
        "Videos longer than this are rejected with YOUTUBE_TOO_LONG.",
    )
    youtube_download_timeout_seconds: int = Field(
        default=3600,
        description="Timeout for yt-dlp download of a YouTube video (default: 1 hour). "
        "Must be large enough to cover the slowest download up to "
        "``youtube_max_duration_seconds``; increase this if long videos start "
        "failing with YOUTUBE_DOWNLOAD_FAILED due to timeout.",
    )
    no_speech_filter_threshold: float = Field(
        default=0.8,
        description=(
            "Whisper no_speech_prob threshold (0.0-1.0). Segments above this "
            "are discarded. Use 0.8 for noisy lecture halls, 0.6 for studios, "
            "1.0 to disable."
        ),
    )


class IngestionWorkerSettings(BaseModel):
    """Configuration of the pull-based ingestion worker.

    The worker discovers its Artemis upstreams from their authenticated health
    checks (each announces its own base URL in a header), so there is no
    upstream configuration here and Iris keeps no standing knowledge of its
    callers. It claims lecture ingestion jobs from every discovered upstream
    when it has free capacity and renews a lease for every run it executes on
    the fixed heartbeat interval. capacity is shared across all upstreams and is
    the effective parallelism: this process only ever takes what it can run.
    The worker always runs: Artemis no longer pushes lecture ingestion jobs, so
    the worker is the only way they reach Iris.
    """

    capacity: int = Field(
        default=2,
        ge=1,
        description=(
            "Max concurrent ingestion jobs this worker executes. Zero would leave "
            "the worker polling and heartbeating forever without ever claiming work."
        ),
    )
    poll_interval_seconds: float = Field(
        default=2.0,
        gt=0,
        description=(
            "How often the worker polls upstreams to claim jobs. A non-positive "
            "value makes the wait between polls return immediately, turning the "
            "poll loop into a tight request loop."
        ),
    )
    heartbeat_interval_seconds: float = Field(
        default=5.0,
        gt=0,
        description=(
            "How often the worker renews the lease of every run it executes. Same "
            "non-positive-wait hazard as poll_interval_seconds."
        ),
    )
    heartbeat_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
        le=30,
        description=(
            "Request timeout for heartbeats only; claims keep their own 30 s. Kept "
            "well below the Artemis lease so one hanging upstream cannot make its "
            "runs look dead."
        ),
    )
    # Hostnames (case-insensitive, port ignored) an announced upstream must match to be
    # registered. Empty (the default) accepts any http(s) URL, matching today's zero-config
    # discovery for local and single-tenant deployments. Set this where Iris is reachable by
    # parties other than its own Artemis installations, so a valid API key cannot point the
    # worker's authenticated outbound requests at an arbitrary internal or external address.
    allowed_upstream_hosts: list[str] = Field(default_factory=list)


class LectureIngestionSettings(BaseModel):
    """Tunables for the lecture-ingestion pipeline: vision retries, read-completeness
    guards, and language detection. Defaults match the pipeline's original
    hardcoded values.
    """

    vision_max_attempts: int = Field(
        default=3,
        ge=1,
        description="Max attempts to interpret a slide via the vision LLM before failing the run.",
    )
    vision_concurrency: int = Field(
        default=4,
        ge=1,
        description=(
            "Slides of one lecture unit interpreted by the vision LLM at the same time. Each call waits mostly for "
            "the LLM, so a unit takes about this many times less time; multiply by the ingestion worker's capacity "
            "for the calls one Iris instance can have open at once."
        ),
    )
    segment_summary_concurrency: int = Field(
        default=4,
        ge=1,
        description="Slide segment summaries of one lecture unit generated by the LLM at the same time.",
    )
    skip_check_fetch_limit: int = Field(
        default=10_000,
        ge=1,
        description=(
            "Max rows read when checking whether a unit's stored chunks are already "
            "current and complete, and when counting a unit's distinct ingestion "
            "generations. A read that hits this cap is treated as possibly "
            "truncated/incomplete rather than trusted as a full sample."
        ),
    )
    convergence_max_escalations: int = Field(
        default=0,
        ge=0,
        description=(
            "After write-then-purge, how many times to escalate to a full "
            "delete-and-rewrite if a stale generation the id-scoped purge missed is "
            "still visible, before failing the run so the reconciler retries. "
            "The default 0 fails the run at once and keeps the verified generation: an "
            "escalation deletes it before the rewrite, so a crash in between would "
            "leave the unit empty."
        ),
    )
    census_confirm_concurrency: int = Field(
        default=16,
        ge=1,
        description=(
            "Parallel object-store confirmations (one read per row) while the ingestion "
            "census checks a course for ghost rows. 1 keeps the census sequential."
        ),
    )
    language_detection_min_chars: int = Field(
        default=200,
        ge=1,
        description=(
            "Below this much aggregated deck text, language detection is unreliable "
            "and default_language is used instead of guessing."
        ),
    )
    language_detection_max_chars: int = Field(
        default=10_000,
        ge=1,
        description="Max characters of deck text fed to the language detector per run.",
    )
    default_language: str = Field(
        default="en",
        description="Fallback language (ISO 639-1) when detection is skipped or fails.",
    )

    @model_validator(mode="after")
    def validate_language_detection_bounds(self):
        """Ensure the detector sample window is at least the gating threshold."""
        if self.language_detection_max_chars < self.language_detection_min_chars:
            raise ValueError(
                "language_detection_max_chars must be >= language_detection_min_chars"
            )
        return self


class SolutionChoiceSettings(BaseModel):
    """Model IDs from llm_config.yml for the solution and reflection decisions.

    Use a logos_decision model or a chat model with thinking disabled and top logprobs enabled.
    An unset model disables automatic classification for its AI selection. Explicit choices still work.
    """

    classifier_model: str | None = None
    # Used for students who chose local AI; when unset, their messages are not classified.
    classifier_model_local: str | None = None


class Settings(BaseModel):
    """Settings represents application configuration settings loaded from a YAML file."""

    api_keys: list[APIKeyConfig]
    env_vars: dict[str, str]
    weaviate: WeaviateSettings
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)
    local_llm_enabled: bool = Field(default=True)
    api_docs_enabled: bool = Field(
        default=False,
        description="Serve the interactive API documentation (/docs, /redoc) and the "
        "schema (/openapi.json). Off by default; enable it for local development.",
    )
    llm_configuration: dict[str, LlmVariantConfiguration] = Field(default_factory=dict)
    solution_choice: SolutionChoiceSettings = Field(
        default_factory=SolutionChoiceSettings
    )
    transcription: TranscriptionSettings = Field(default_factory=TranscriptionSettings)
    ingestion_worker: IngestionWorkerSettings = Field(
        default_factory=IngestionWorkerSettings
    )
    lecture_ingestion: LectureIngestionSettings = Field(
        default_factory=LectureIngestionSettings
    )
    watchdog_enabled: bool = Field(
        default=True,
        description="Restart Iris when a model client's connection pool deadlocks "
        "(see iris.watchdog).",
    )
    global_search_rerank_floor: float = Field(
        default=0.10,
        description="Junk floor for global-search candidates: the score below "
        "which a reranked candidate is treated as garbage rather than as a "
        "weak answer. Calibrated against the NEGATIVE distribution, not the "
        "relevant one, because junk scores in a tight, stable band while "
        "relevance does not: across three runs on Qwen3-Reranker-8B, "
        "deliberately irrelevant candidates peaked at 0.065 while genuinely "
        "relevant lecture content sat at 0.24-0.62 and entity records "
        "(30-char titles) at 0.08-0.35. 0.10 sits 0.035 above the junk "
        "ceiling, 3.5x the reranker's measured run-to-run noise (+/-0.01), so "
        "borderline candidates are not decided by serving nondeterminism. It "
        "does clip the very bottom of the entity band: 0.08 would keep ~28 "
        "percent more entity candidates but leaves only 1.5x noise margin over "
        "junk. Revisit once entity search_text enrichment lifts that band. "
        "Volume is capped by `limit`, "
        "not by this value. A query whose candidates ALL fall below the floor "
        "returns no sources - the honest empty state, skipping the answer LLM. "
        "Set to 0.0 for log-only calibration. Only applied when the resolved "
        "reranker's config entry declares rerank_floor_calibrated=true "
        "(RerankModel.rerank_floor_calibrated) - a different model's scores "
        "are not on this scale, so this value would gate them arbitrarily.",
    )
    global_search_expand_units: bool = Field(
        default=True,
        description="Graph expansion for the ANSWER path: once a candidate "
        "survives the floor, fetch the rest of its lecture unit's material by "
        "structural join instead of making each sibling win its own ranking "
        "slot. Measured on the scattered-scenario harness: at least one "
        "relevant item is returned for 93 percent of queries, but every "
        "collection holding relevant material is represented for only 16 "
        "percent - the anchor is found, the rest loses the ranking contest. A "
        "join has 100 percent recall by construction, which turns a "
        "multi-collection conjunction into the single question of whether the "
        "anchor was right. Not applied to the instant results list, which is a "
        "ranked list by contract and has a ~400ms budget.",
    )
    global_search_expand_max_units: int = Field(
        default=4,
        description="How many distinct lecture units to expand, taken in rank "
        "order. Bounds both the fetch and the context handed to the answer LLM.",
    )
    global_search_expand_per_unit: int = Field(
        default=3,
        description="Extra passages pulled per expanded unit. Siblings are "
        "appended after the ranked anchors and inherit their anchor's score, so "
        "ordering is unchanged for everything that earned its place.",
    )
    global_search_expand_fetch_limit: int = Field(
        default=200,
        description="Per-collection cap on the expansion join. Deliberately "
        "larger than max_units * per_unit: numeric unit ids collide across "
        "Artemis instances sharing one Weaviate, so over-fetching and filtering "
        "on the full (base_url, course_id, lecture_unit_id) key is what keeps "
        "another instance's unit out of the results.",
    )
    global_search_rerank_results_list: bool = Field(
        default=False,
        description="Also rerank the instant results list (SKIP_AI / REST "
        "search). The AI answer path is always reranked. Off by default: the "
        "list is requested on every pause in typing, and a load test of "
        "Qwen3-Reranker-8B on Logos sustained only 0.5-0.75 requests per "
        "second with 25 candidates (about 1.2 s p50, 2 s p95 per request), "
        "while reranking the real top 25 did not improve the list order. "
        "Enable only with reranker capacity well above the expected search rate.",
    )
    global_search_rerank_list_timeout_s: float = Field(
        default=2.0,
        description="Rerank wall-clock budget for the instant results list, in "
        "seconds. A slow rerank call degrades to the fused ordering at this "
        "budget instead of pinning the list at the answer path's longer "
        "timeout (which can exceed the caller's own timeout and surface as a "
        "failed search in the UI).",
    )
    global_search_lane_depth_max: int = Field(
        default=10_000,
        description="Upper bound on the per-lane candidate depth while "
        "retrying for enough visible results. Release-date and slide-"
        "visibility filtering happens AFTER retrieval, so a fixed-depth fetch "
        "can be entirely consumed by unreleased or hidden rows while a "
        "visible, relevant result sits just beyond that depth; the search "
        "doubles the depth and retries until enough visible candidates "
        "survive filtering, a lane is exhausted, or this cap is hit.",
    )

    @classmethod
    def get_settings(cls):
        """Get the settings from the configuration file."""
        file_path_env = os.environ.get("APPLICATION_YML_PATH")
        if not file_path_env:
            raise EnvironmentError(
                "APPLICATION_YML_PATH environment variable is not set."
            )

        file_path = Path(file_path_env)
        try:
            with open(file_path, "r", encoding="utf-8") as file:
                settings_file = yaml.safe_load(file)
            return cls.model_validate(settings_file)
        except FileNotFoundError as e:
            raise FileNotFoundError(
                f"Configuration file not found at {file_path}."
            ) from e
        except yaml.YAMLError as e:
            raise yaml.YAMLError(f"Error parsing YAML file at {file_path}.") from e

    def set_env_vars(self):
        """Set environment variables from the settings."""
        for key, value in self.env_vars.items():
            os.environ[key] = value


settings = Settings.get_settings()
