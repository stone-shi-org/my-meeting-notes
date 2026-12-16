"""Application settings.

Two layers, in precedence order:

1. ``app_settings`` rows in the database (runtime-editable from the Settings page)
2. ``Settings`` below, populated from ``.env`` / environment

Use :func:`effective` to read anything a user is allowed to change at runtime; read
``get_settings()`` directly only for values that are fixed for the process lifetime
(paths, ports, worker counts).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Keys that live in the app_settings table and may be overridden at runtime.
# value_type drives coercion on the way out; is_secret drives masking in the API.
RUNTIME_KEYS: dict[str, tuple[str, bool]] = {
    # Which backend the batch diarizer talks to: "live_stt" (default) is the
    # existing self-hosted OpenAI-compatible service below (diarization_url/
    # _model/_api_key) -- the name is a historical accident (that service
    # happens to be hosted at a host literally named "live-stt" on at least
    # one deployment) and has nothing to do with live_caption_backend's own
    # "live_stt" value, which is a completely different gRPC streaming
    # protocol used only by Live Captions. "pyannote_ai" is the real
    # api.pyannote.ai cloud service (pyannote_ai_api_key below) -- an async
    # job-submission REST API, not a multipart POST to a configurable URL,
    # so it has no diarization_url/diarization_model equivalent of its own.
    "diarization_backend": ("str", False),
    "diarization_url": ("str", False),
    "diarization_model": ("str", False),
    "diarization_api_key": ("str", True),
    # Bounds the whole diarization call, retries included. For live-stt's
    # Nemotron-3.5-Transcribe backend (LS-19) set it to about 3600: a job can
    # sit in live-stt's own queue for up to 30 min behind live calls before
    # processing even starts.
    "diarization_timeout_sec": ("int", False),
    # How many times a 503 *with* Retry-After is retried (diarize.diarize_sync)
    # -- live-stt's queue timeout or a crashed sidecar. 0 disables retrying.
    "diarization_503_max_retries": ("int", False),
    # Only drives the synthesised progress bar. About 0.04 for live-stt's
    # Nemotron-Transcribe backend (measured 27x realtime).
    "diarize_seconds_per_audio_second": ("float", False),
    # Bearer token for api.pyannote.ai, only read while diarization_backend
    # is "pyannote_ai". No base URL setting -- pyannote.ai has exactly one
    # hosted endpoint (see services/pyannote_cloud.BASE_URL), unlike the
    # self-hosted backend above which can be pointed at any deployment.
    "pyannote_ai_api_key": ("str", True),
    # The `model` field on POST /diarize -- pyannote.ai's own three choices
    # ("precision-3", "precision-2", "community-1"), not a free-text field/
    # dropdown like diarization_model above, since there is no /v1/models
    # catalog to populate one from. "precision-2" is pyannote.ai's own
    # default when this is omitted.
    "pyannote_ai_model": ("str", False),
    # The `transcriptionConfig.model` field, sent alongside `transcription:
    # true` -- which STT model pyannote.ai runs to produce the words, not
    # which diarization model above. "parakeet-tdt-0.6b-v3" is pyannote.ai's
    # own default when transcriptionConfig is omitted entirely.
    "pyannote_ai_transcribe_model": ("str", False),
    # Opt-in audio splitting/stitching for the self-hosted combined diarizer
    # (see pipeline._diarize_in_chunks). Off by default so backends that
    # handle long recordings themselves (e.g. live-stt's Nemotron-Transcribe,
    # which windows audio and matches speakers across windows) are never
    # pre-empted by client-side splitting. Turn on for models with an
    # internal per-request output budget like vibevoice-cpp-asr. Unused while
    # diarize_only is on or diarization_backend is "pyannote_ai".
    "diarize_chunk_enabled": ("bool", False),
    "diarize_chunk_threshold_sec": ("float", False),
    "diarize_chunk_size_sec": ("float", False),
    # See Settings.diarize_only's comment. transcribe_* mirrors
    # diarization_url/_model/_api_key/_timeout_sec exactly, for the separate
    # service that supplies text when the diarization service above doesn't.
    "diarize_only": ("bool", False),
    "transcribe_url": ("str", False),
    "transcribe_model": ("str", False),
    "transcribe_api_key": ("str", True),
    "transcribe_timeout_sec": ("int", False),
    "llm_base_url": ("str", False),
    "llm_api_key": ("str", True),
    "llm_model": ("str", False),
    # Models selectable in the AI chat panels, in addition to llm_model (which
    # is always implicitly allowed -- see llm_svc.enabled_chat_models). Stored
    # as a JSON array of strings in 'name1=id1' format (supporting quotes and
    # spaces, e.g. '"OpenAI GPT 5.5"=cx/gpt-5.5-low') or raw model IDs;
    # empty means "chat offers no choice, just llm_model".
    "llm_chat_models": ("json", False),
    "llm_ssl_verify": ("bool", False),
    "llm_timeout_sec": ("int", False),
    "web_search_base_url": ("str", False),
    "web_search_api_key": ("str", True),
    "web_search_timeout_sec": ("int", False),
    "summary_prompt_name": ("str", False),
    # A separate model for ranking match candidates, reusing llm_base_url/
    # llm_api_key/llm_ssl_verify/llm_timeout_sec (same idea as insights_model).
    # Unlike insights_model, empty does NOT mean "feature off" -- matching
    # always needs a model -- it means "fall back to llm_model", resolved in
    # matching.rank_sync. Worth a cheaper model of its own: matching runs far
    # more often than a summary does, especially with auto_match_enabled on.
    "matching_model": ("str", False),
    # Semantic pre-filter ahead of the ranking LLM call (MMN-7 Part B): embeds
    # the meeting/thread context and each gathered candidate, drops anything
    # below embedding_min_score *before* paying for a ranking prompt on it,
    # and skips the ranking call entirely when everything is filtered out --
    # see matching._embedding_prefilter. Own base_url/api_key/model/timeout,
    # not llm_base_url/llm_api_key: confirmed on MMN-7 that the embedding
    # model can be served from a different deployment than the chat model,
    # even behind the same gateway. Off by default, same reasoning as
    # auto_match_enabled -- it spends its own quota and a misconfigured
    # endpoint would otherwise start silently dropping real candidates the
    # moment it's turned on.
    "embedding_enabled": ("bool", False),
    "embedding_base_url": ("str", False),
    "embedding_api_key": ("str", True),
    "embedding_model": ("str", False),
    "embedding_timeout_sec": ("int", False),
    # Cosine-similarity floor, not a tuned value -- there's no labelled
    # dataset in this repo to calibrate against. Admin-tunable per deployment.
    "embedding_min_score": ("float", False),
    "match_window_days_before": ("int", False),
    "match_window_days_after": ("int", False),
    "match_window_calendar_days_before": ("int", False),
    "match_window_calendar_days_after": ("int", False),
    "match_max_candidates": ("int", False),
    "match_max_keywords": ("int", False),
    # Periodic re-matching. Off by default: it spends LLM budget and provider
    # quota on its own schedule, which is not something to switch on for an
    # operator without them asking for it.
    "auto_match_enabled": ("bool", False),
    "auto_match_interval_minutes": ("int", False),
    "auto_match_threshold": ("float", False),
    "auto_match_max_threads_per_cycle": ("int", False),
    "auto_match_idle_days": ("int", False),
    # Periodic, unattended email backfill (bodies + summaries) across every
    # user's own threads -- the same "off by default, spends quota on its own
    # schedule" reasoning as auto_match_enabled above. Global and admin-gated
    # like every other app_settings row; the sweep itself still only ever acts
    # on each user's own threads and connected accounts, exactly as the manual
    # /api/email-backfill/* routes already do per request.
    "auto_backfill_enabled": ("bool", False),
    "auto_backfill_interval_minutes": ("int", False),
    # Bounds one sweep, same role as auto_match_max_threads_per_cycle: whatever
    # is skipped is oldest-swept-first next time, so nobody is starved.
    "auto_backfill_max_users_per_cycle": ("int", False),
    # Bounds how many bounded bodies/summaries batches one user's backfill
    # runs per cycle, so one huge backlog cannot monopolize a tick.
    "auto_backfill_max_rounds_per_user": ("int", False),
    "page_size_default": ("int", False),
    # The MCP server at /mcp (MMN-14). On by default -- the reviewer's call: the
    # endpoint is useless without a personal API token, which nobody has until
    # they create one in Settings -> MCP server, so "on" exposes nothing by
    # itself. Off makes /mcp a 404, re-read on every request (no restart).
    "mcp_enabled": ("bool", False),
    # Where this app is reachable, used to build OAuth redirect URIs. Google
    # only accepts https:// or http://localhost, so a LAN address here will be
    # rejected by the provider, not by us.
    "public_base_url": ("str", False),
    # OAuth *client* registration is necessarily app-level: the redirect URI has
    # to be pre-registered with the provider. Each user still authorises their
    # own account, and their tokens are per-user.
    "google_client_id": ("str", False),
    "google_client_secret": ("str", True),
    "zoho_client_id": ("str", False),
    "zoho_client_secret": ("str", True),
    # Zoho is regional: an account lives in one data centre and its API hosts
    # carry that suffix. The wrong one authenticates fine and returns nothing.
    "zoho_dc": ("str", False),
    # Telegram push notifications. Off by default, same reasoning as
    # auto_match_enabled: a working bot token is enough to spam a channel, not
    # something to switch on for an operator without them asking for it.
    # The bot itself is app-wide, admin-configured infrastructure; who it
    # actually messages is per-user now (users.telegram_chat_id and the four
    # users.telegram_notify_* columns in LATE_COLUMNS), not a setting here.
    "telegram_enabled": ("bool", False),
    "telegram_bot_token": ("str", True),
    # Realtime-session text captions during an active recording. Off by
    # default: every open connection holds a persistent session per channel
    # open for the whole recording, on a box that also serves the LLM and the
    # real diarizer, and an operator should opt into that load deliberately --
    # same reasoning as auto_match_enabled, not the env-only
    # dev_provider_enabled bar, since nothing here is written anywhere for
    # good.
    "live_caption_enabled": ("bool", False),
    # How often channel_worker commits whatever audio has been forwarded
    # since the last commit. Server-side VAD is deliberately off (see
    # live_caption.py's module docstring: it only commits on a real pause,
    # so continuous speech got zero captions until the speaker stopped) --
    # this is what actually bounds "how long until words show up" now.
    # Tuned low: a manual commit measured ~50-150ms turnaround against this
    # deployment, cheap enough that a snappier cadence costs little.
    # channel_worker_transcriptions (live_caption_backend="transcriptions")
    # reuses the same setting as its chunk length -- there is no separate
    # window/chunk setting any more, see that function's docstring.
    "live_caption_commit_interval_sec": ("float", False),
    # How long one channel's /v1/realtime connection is allowed to take to
    # open and complete its session.update handshake before that channel
    # gives up for the rest of the recording (see live_caption.py's
    # _open_session). Generous on purpose: this is a cold-start budget paid
    # once per channel per recording, not a per-caption one -- there is no
    # equivalent of the old per-window round trip to bound any more, since a
    # session, once open, just stays open. Shared across all three backends
    # (unlike url/api_key/model below): it bounds a connect handshake for
    # realtime, and doubles as the per-call timeout for transcriptions'
    # periodic POSTs -- live_stt's gRPC stream doesn't use it at all.
    "live_caption_timeout_sec": ("int", False),
    # ISO-639-1 code ("en"), not a language name ("english") -- carried over
    # from the same requirement on the old per-chunk route, unconfirmed on
    # this one but kept narrow rather than risk the same silent breakage.
    # Empty means "let the model auto-detect", right for a genuinely
    # multilingual meeting. This is only the *default*: the recorder UI lets
    # someone pick a language per recording before Start (a `language`
    # websocket query param, checked in live_caption_ws before falling back
    # to this), for a one-off meeting in a different language than usual
    # without a trip to Settings.
    "live_caption_language": ("str", False),
    # Backend type for live captions: "live_stt" (gRPC), "realtime"
    # (persistent /v1/realtime WebSocket session, the default), or
    # "transcriptions" (periodic POST to the stateless /v1/audio/transcriptions
    # route -- see live_caption.py's module docstring for why this is the
    # last resort of the three, not the default).
    #
    # Each of the three below is fully independent -- its own url, api_key
    # and model, never falling back to another backend's or to the batch
    # diarizer's diarization_url/diarization_api_key. They used to share
    # diarization_url/diarization_api_key (realtime, transcriptions) or a
    # single live_caption_model (all three), which meant switching
    # live_caption_backend and back could silently lose whatever model had
    # been typed for the backend just left, and editing the Diarization panel
    # could change what live captions talked to without anyone touching this
    # page at all. See services/diarize.migrate_live_caption_backend_settings
    # for the one-time upgrade that split those old shared values apart.
    "live_caption_backend": ("str", False),
    # Host:port for the standalone live-stt gRPC service (e.g. "localhost:4030").
    "live_caption_live_stt_url": ("str", False),
    # gRPC has no built-in auth story here -- sent as an ("authorization", key)
    # metadata pair on the Transcribe call when set, skipped entirely when not
    # (see routers/live_caption.channel_worker_livestt).
    "live_caption_live_stt_api_key": ("str", True),
    "live_caption_live_stt_model": ("str", False),
    # The literal ws(s)://.../v1/realtime URL -- not derived from
    # diarization_url any more (see services/diarize.realtime_url, now only
    # used by the one-time settings migration above).
    "live_caption_realtime_url": ("str", False),
    "live_caption_realtime_api_key": ("str", True),
    # Must be registered on that backend as a realtime *pipeline* model --
    # confirmed against this deployment that every plain ASR/LLM model
    # (including the batch diarizer's own diarization_model) gets rejected
    # outright with "Model is not a pipeline model" the moment a /v1/realtime
    # connection is opened for it. Deliberately no "empty means fall back to
    # diarization_model" behaviour: diarization_model is essentially never a
    # realtime pipeline model, so falling back to it would just swap one
    # guaranteed rejection for another.
    "live_caption_realtime_model": ("str", False),
    # The literal .../v1/audio/transcriptions URL -- not derived from
    # diarization_url any more (see services/diarize.transcriptions_url, now
    # only used by the one-time settings migration above).
    "live_caption_transcriptions_url": ("str", False),
    "live_caption_transcriptions_api_key": ("str", True),
    "live_caption_transcriptions_model": ("str", False),


    # Periodic LLM analysis of the rolling live-caption transcript during a
    # recording (see routers/insights.py) -- a distinct model from llm_model,
    # reusing llm_base_url/llm_api_key/llm_ssl_verify/llm_timeout_sec, since
    # this wants a cheaper/faster model than the one tuned for a full-length
    # summary. Empty model means "not configured": no separate *_enabled
    # flag, because setting a model here already is the opt-in -- unlike
    # live captions this is a plain periodic POST driven by a visibly open
    # panel, not a background connection that outlives the user noticing it.
    "insights_model": ("str", False),
    "insights_interval_sec": ("int", False),
}


class Settings(BaseSettings):
    """Environment-backed configuration. All variables are prefixed ``MMN_``."""

    model_config = SettingsConfigDict(
        env_prefix="MMN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- server -------------------------------------------------------------
    host: str = "0.0.0.0"
    port: int = 8000
    log_level: str = "INFO"
    data_dir: Path = Path("data")

    # --- auth ---------------------------------------------------------------
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str = "password"
    session_cookie_name: str = "mmn_session"
    session_cookie_secure: bool = False
    session_ttl_hours: int = 336  # 14 days
    password_min_length: int = 10

    # --- diarization --------------------------------------------------------
    # See RUNTIME_KEYS above for what "live_stt" vs "pyannote_ai" means here.
    diarization_backend: str = "live_stt"
    diarization_url: str = "http://diarization.internal.example:4012/v1/audio/diarization"
    diarization_model: str = "vibevoice-cpp-asr"
    diarization_api_key: str = ""
    diarization_timeout_sec: int = 1800  # ~3600 for live-stt Nemotron-Transcribe
    diarization_503_max_retries: int = 3
    pyannote_ai_api_key: str = ""
    pyannote_ai_model: str = "precision-2"
    pyannote_ai_transcribe_model: str = "parakeet-tdt-0.6b-v3"
    diarize_fake: bool = False
    diarize_fake_delay_sec: float = 2.0
    # Wall-clock seconds of processing per second of audio; used to synthesise a
    # progress bar for a service that reports none. Calibrated from a 22.5 min sample
    # on vibevoice; about 0.04 for live-stt Nemotron-Transcribe (27x realtime).
    diarize_seconds_per_audio_second: float = 0.3
    # Opt-in chunking: when diarize_chunk_enabled is True, a recording longer
    # than diarize_chunk_threshold_sec is diarized in pieces of
    # diarize_chunk_size_sec instead of one request (see
    # pipeline._diarize_in_chunks). Off by default -- no automatic splitting
    # or model-name heuristics. Turn on for models with an internal output
    # budget like vibevoice-cpp-asr (confirmed on a real ~59 min recording,
    # meeting 24, that came back as one degenerate segment holding a truncated
    # JSON dump instead of real turns, while a ~57 min recording with less to
    # say in it diarized fine). Leave off for backends like live-stt's
    # Nemotron-Transcribe that window long recordings and match speakers across
    # seams themselves.
    diarize_chunk_enabled: bool = False
    diarize_chunk_threshold_sec: float = 3000.0  # 50 min
    diarize_chunk_size_sec: float = 1500.0  # 25 min
    # "Diarization only": the configured diarization service above only ever
    # produces speaker turns with empty text (e.g. pyannote-based backends),
    # so a separate transcription service below supplies the words, aligned
    # to those turns by timestamp overlap in
    # pipeline._combine_diarization_and_transcript. Bypasses chunking
    # entirely -- confirmed on meeting 24's full ~59 min recording, this path
    # handled it in one request each, no chunk budget to overrun.
    diarize_only: bool = False
    transcribe_url: str = ""
    transcribe_model: str = ""
    transcribe_api_key: str = ""
    transcribe_timeout_sec: int = 1800

    # --- llm ----------------------------------------------------------------
    llm_base_url: str = "https://llm.internal.example/v1"
    llm_api_key: str = ""
    llm_model: str = "localai/qwen3.6-35b-a3b"
    llm_chat_models: list[str] = Field(default_factory=list)

    @field_validator("llm_chat_models", mode="before")
    @classmethod
    def _parse_chat_models(cls, v: Any) -> list[str]:
        if v is None:
            return []
        if isinstance(v, str):
            v_str = v.strip()
            if not v_str:
                return []
            try:
                parsed_json = json.loads(v_str)
                if isinstance(parsed_json, list):
                    return [str(x) for x in parsed_json]
            except Exception:
                pass
            from app.services.llm import split_model_specs
            return split_model_specs(v_str)
        if isinstance(v, list):
            return [str(x) for x in v]
        return v
    llm_ssl_verify: bool = True
    llm_timeout_sec: int = 600
    summary_prompt_name: str = "summary_prompt"
    summary_max_input_tokens: int = 24000

    # --- web search -----------------------------------------------------------
    # The AI chat's web_search tool -- an OpenAI-compatible-adjacent search API
    # (POST {base_url}/v1/search, {"query": ...}), same key/base_url shape as
    # the llm block above. Empty means the tool is off: format_tool_result()
    # says so rather than trying to reach a blank host.
    web_search_base_url: str = ""
    web_search_api_key: str = ""
    web_search_timeout_sec: int = 20

    # --- mcp ----------------------------------------------------------------
    mcp_calendar_url: str = "http://calendar-mcp.internal.example:4006"
    mcp_calendar_token: str = ""
    mcp_email_url: str = "http://email-mcp.internal.example:4003"
    mcp_email_token: str = ""
    mcp_profile: str = "default"
    mcp_timeout_sec: int = 60

    # --- embeddings (matching's semantic pre-filter) -------------------------
    # See RUNTIME_KEYS above. Off by default; base_url/model default to a
    # deployment confirmed to serve embeddings on MMN-7, but only take effect
    # once embedding_enabled is switched on.
    embedding_enabled: bool = False
    embedding_base_url: str = "https://llm.internal.example/v1"
    embedding_api_key: str = ""
    embedding_model: str = "lmstudio/text-embedding-qwen3-embedding-0.6b"
    embedding_timeout_sec: int = 120
    embedding_min_score: float = 0.3

    # --- search (MMN-15) -----------------------------------------------------
    # Env-only, deliberately not RUNTIME_KEYS: these are operator knobs, not
    # something to flip from the UI. The indexer task is on in production; the
    # test suite switches it off so a background thread never races a test
    # that drives services/search_index.py directly.
    search_indexer_enabled: bool = True
    search_reconcile_interval_minutes: int = 60

    # --- matching -----------------------------------------------------------
    # See RUNTIME_KEYS above -- blank means "use llm_model", resolved in
    # matching.rank_sync, not here.
    matching_model: str = ""
    match_window_days_before: int = 7
    match_window_days_after: int = 14
    # Calendars are cheap to search broadly (a date-range list call, not a
    # keyword search) and interviews/appointments are booked further out than
    # a stray email ever sits unanswered, so calendar gets its own, wider window.
    match_window_calendar_days_before: int = 60
    match_window_calendar_days_after: int = 60
    match_max_candidates: int = 25
    match_max_keywords: int = 8

    # --- automatic re-matching ----------------------------------------------
    auto_match_enabled: bool = False
    auto_match_interval_minutes: int = 30
    # Deliberately well above SUGGEST_THRESHOLD (0.6). Suggesting is reversible
    # with a glance; attaching without being asked is not, so the bar is higher.
    auto_match_threshold: float = 0.8
    # Bounds one sweep: with many threads the rest simply wait for the next tick,
    # rather than every provider seeing a burst of N searches at once.
    auto_match_max_threads_per_cycle: int = 20
    # A thread nobody has touched in this long stops being watched. Without it
    # the sweep grows forever and spends its whole budget on dead work.
    auto_match_idle_days: int = 30
    # How often the loop wakes to look for due threads. Process-lifetime, not
    # runtime-editable: it only bounds the granularity of the interval above.
    auto_match_tick_seconds: int = 60

    # --- automatic email backfill --------------------------------------------
    auto_backfill_enabled: bool = False
    # Per account, not global -- 120 means each account's backlog is revisited
    # every two hours.
    auto_backfill_interval_minutes: int = 120
    auto_backfill_max_users_per_cycle: int = 20
    auto_backfill_max_rounds_per_user: int = 20
    # Process-lifetime, not runtime-editable -- same split as
    # auto_match_tick_seconds above, it only bounds the granularity of the
    # interval setting.
    auto_backfill_tick_seconds: int = 60

    # --- jobs ---------------------------------------------------------------
    job_concurrency: int = 2
    jobs_resume_on_start: bool = True
    job_stale_seconds: int = 3600
    job_shutdown_grace_sec: int = 10

    # --- uploads ------------------------------------------------------------
    max_upload_mb: int = 1024
    long_audio_warn_sec: int = 1800

    # --- development ---------------------------------------------------------
    # The Development provider: a calendar and inbox you fill in by hand, so the
    # match pipeline and the follow-up sweep can be exercised without a real
    # account. Same idea as diarize_fake above, for the other expensive external
    # dependency.
    #
    # Deliberately env-only and absent from RUNTIME_KEYS: a real deployment must
    # not be one checkbox in Settings away from feeding itself invented email,
    # and anything attached from it lands in thread_emails for good.
    dev_provider_enabled: bool = False

    # --- secrets ------------------------------------------------------------
    # Encrypts per-user integration credentials. Blank means "generate and keep
    # data/secret.key"; set it explicitly to hold the key outside the volume the
    # database lives in. Any string works -- it is normalised into a Fernet key.
    secret_key: str = ""

    # --- oauth --------------------------------------------------------------
    public_base_url: str = "http://localhost:4020"
    google_client_id: str = ""
    google_client_secret: str = ""
    zoho_client_id: str = ""
    zoho_client_secret: str = ""
    zoho_dc: str = "com"

    # --- telegram -------------------------------------------------------------
    telegram_enabled: bool = False
    telegram_bot_token: str = ""

    # --- live captions ----------------------------------------------------
    # See RUNTIME_KEYS above for why this is a Settings toggle rather than an
    # env-only flag, and for why each backend below owns its own url/api_key/
    # model rather than sharing diarization_url/diarization_api_key or one
    # another's model.
    live_caption_enabled: bool = False
    # See RUNTIME_KEYS above -- server VAD is off, so this is what actually
    # paces captions now.
    live_caption_commit_interval_sec: float = 2.0
    # See RUNTIME_KEYS above -- a per-channel connect+handshake budget, not a
    # per-caption one.
    live_caption_timeout_sec: int = 45
    # ISO-639-1 code, or empty for auto-detect -- see RUNTIME_KEYS above.
    live_caption_language: str = ""
    live_caption_backend: str = "live_stt"
    live_caption_live_stt_url: str = "localhost:4030"
    live_caption_live_stt_api_key: str = ""
    live_caption_live_stt_model: str = "realtime_eou_120m-v1"
    # Blank on purpose: unlike live_stt above, there's no host:port this app
    # can assume -- an operator turning this backend on must supply the
    # actual ws(s)://.../v1/realtime URL for their own deployment.
    live_caption_realtime_url: str = ""
    live_caption_realtime_api_key: str = ""
    # The one model confirmed registered as a realtime pipeline on the
    # deployment this was built against; an operator pointing at a different
    # backend will need to confirm what that instance has registered the
    # same way.
    live_caption_realtime_model: str = "lfm2.5-audio-1.5b-realtime"
    live_caption_transcriptions_url: str = ""
    live_caption_transcriptions_api_key: str = ""
    live_caption_transcriptions_model: str = ""



    # --- insights ---------------------------------------------------------
    # See RUNTIME_KEYS above. 30s balances "feels live" against the cost of a
    # real reasoning call (not just ASR, like live captions) on every tick,
    # and gives a topic or a question a few exchanges to become unambiguous
    # before the model is asked to judge it.
    insights_model: str = ""
    insights_interval_sec: int = 30

    # --- MCP server (MMN-14) ------------------------------------------------
    # See RUNTIME_KEYS above.
    mcp_enabled: bool = True

    # --- misc ---------------------------------------------------------------
    page_size_default: int = 20
    page_size_max: int = 100
    web_dist: Path = Path("web/dist")

    allowed_origins: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def allowed_origin_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """Drop the cached Settings. Tests use this after mutating the environment."""
    get_settings.cache_clear()


def _coerce(raw: str | None, value_type: str) -> Any:
    if raw is None:
        return None
    if value_type == "int":
        return int(raw)
    if value_type == "float":
        return float(raw)
    if value_type == "bool":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    if value_type == "json":
        return json.loads(raw)
    return raw


def effective(conn, key: str) -> Any:
    """Resolve a runtime-overridable setting: DB row wins, else the env-backed default.

    ``conn`` may be ``None``, in which case only the env layer is consulted.
    """
    if key not in RUNTIME_KEYS:
        raise KeyError(f"{key!r} is not a runtime-overridable setting")

    value_type, _ = RUNTIME_KEYS[key]

    if conn is not None:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (key,)
        ).fetchone()
        # An empty string means "unset" so a cleared field falls back to .env
        # rather than silently disabling the feature.
        if row is not None and row["value"] not in (None, ""):
            return _coerce(row["value"], value_type)

    return getattr(get_settings(), key)
