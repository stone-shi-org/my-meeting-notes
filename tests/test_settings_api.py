"""Settings, prompt editing and MCP configuration endpoints."""

from __future__ import annotations

import pytest

from app.db import get_conn


# --------------------------------------------------------------------------- #
# App settings
# --------------------------------------------------------------------------- #


def test_settings_list_every_runtime_key(user_client):
    body = user_client.get("/api/settings").json()["settings"]
    for key in (
        "llm_base_url", "llm_model", "matching_model", "diarization_url",
        "diarization_backend", "pyannote_ai_api_key", "pyannote_ai_model",
        "pyannote_ai_transcribe_model",
        "match_max_candidates",
        "web_search_base_url", "web_search_api_key", "web_search_timeout_sec",
        "diarize_only", "transcribe_url", "transcribe_model", "transcribe_api_key",
        "transcribe_timeout_sec", "diarize_chunk_enabled", "diarize_chunk_threshold_sec",
        "diarize_chunk_size_sec",
        "embedding_enabled", "embedding_base_url", "embedding_api_key", "embedding_model",
        "embedding_timeout_sec", "embedding_min_score",
        "diarization_503_max_retries", "diarize_seconds_per_audio_second",
    ):
        assert key in body


def test_diarize_only_round_trips_as_a_bool(admin_client):
    admin_client.put("/api/settings", json={"values": {"diarize_only": True}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarize_only"]["value"] is True
    assert body["diarize_only"]["type"] == "bool"


def test_chunk_settings_round_trip_as_floats(admin_client):
    admin_client.put(
        "/api/settings",
        json={"values": {"diarize_chunk_threshold_sec": 1800.0, "diarize_chunk_size_sec": 900.0}},
    )
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarize_chunk_threshold_sec"]["value"] == 1800.0
    assert body["diarize_chunk_size_sec"]["value"] == 900.0


def test_diarize_chunk_enabled_defaults_off_and_round_trips_as_bool(admin_client):
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarize_chunk_enabled"]["value"] is False
    assert body["diarize_chunk_enabled"]["type"] == "bool"

    admin_client.put("/api/settings", json={"values": {"diarize_chunk_enabled": True}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarize_chunk_enabled"]["value"] is True

    admin_client.put("/api/settings", json={"values": {"diarize_chunk_enabled": "false"}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarize_chunk_enabled"]["value"] is False


def test_transcribe_api_key_is_masked_like_every_other_secret(admin_client, isolated_settings):
    admin_client.put("/api/settings", json={"values": {"transcribe_api_key": "sk-transcribe-real"}})

    shown = admin_client.get("/api/settings").json()["settings"]["transcribe_api_key"]
    assert shown["is_secret"] is True
    assert shown["value"].startswith("••••")
    assert "sk-transcribe-real" not in shown["value"]

    # And the masked round-trip convention holds for it too.
    admin_client.put("/api/settings", json={"values": {"transcribe_api_key": shown["value"]}})
    with get_conn(isolated_settings.db_path) as conn:
        stored = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'transcribe_api_key'"
        ).fetchone()[0]
    assert stored == "sk-transcribe-real"


def test_diarization_backend_round_trips_and_defaults_to_live_stt(admin_client):
    """live_stt is the backward-compatible default -- an existing deployment
    that has never touched this setting must keep behaving exactly as it did
    before pyannote.ai support existed."""
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarization_backend"]["value"] == "live_stt"

    admin_client.put("/api/settings", json={"values": {"diarization_backend": "pyannote_ai"}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarization_backend"]["value"] == "pyannote_ai"


def test_pyannote_ai_api_key_is_masked_like_every_other_secret(admin_client, isolated_settings):
    admin_client.put("/api/settings", json={"values": {"pyannote_ai_api_key": "pyk-real-key"}})

    shown = admin_client.get("/api/settings").json()["settings"]["pyannote_ai_api_key"]
    assert shown["is_secret"] is True
    assert shown["value"].startswith("••••")
    assert "pyk-real-key" not in shown["value"]

    admin_client.put("/api/settings", json={"values": {"pyannote_ai_api_key": shown["value"]}})
    with get_conn(isolated_settings.db_path) as conn:
        stored = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'pyannote_ai_api_key'"
        ).fetchone()[0]
    assert stored == "pyk-real-key"


def test_diarization_backend_switch_keeps_the_local_backend_settings_intact(admin_client):
    """Switching to pyannote_ai and back must not clobber the self-hosted
    backend's own url/model/api_key -- same independence guarantee
    test_live_caption_backends_keep_independent_settings_across_switches
    already holds the three live-caption backends to."""
    admin_client.put(
        "/api/settings",
        json={
            "values": {
                "diarization_backend": "live_stt",
                "diarization_url": "http://my-diarizer.test/v1/audio/diarization",
                "diarization_model": "vibevoice-cpp-asr",
                "pyannote_ai_api_key": "pyk-real-key",
            }
        },
    )

    admin_client.put("/api/settings", json={"values": {"diarization_backend": "pyannote_ai"}})
    admin_client.put("/api/settings", json={"values": {"diarization_backend": "live_stt"}})

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["diarization_url"]["value"] == "http://my-diarizer.test/v1/audio/diarization"
    assert body["diarization_model"]["value"] == "vibevoice-cpp-asr"
    assert body["pyannote_ai_api_key"]["value"].startswith("••••")


def test_secrets_are_masked_on_read(user_client):
    body = user_client.get("/api/settings").json()["settings"]
    assert body["llm_api_key"]["is_secret"] is True
    value = body["llm_api_key"]["value"]
    assert value is None or value.startswith("••••")
    assert "test-llm-key" not in (value or "")


def test_non_secrets_are_shown_in_full(user_client):
    body = user_client.get("/api/settings").json()["settings"]
    assert body["llm_model"]["value"]
    assert body["llm_model"]["is_secret"] is False


def test_updating_a_setting_takes_effect(admin_client):
    resp = admin_client.put(
        "/api/settings", json={"values": {"llm_model": "changed/model"}}
    )
    assert resp.status_code == 200
    assert resp.json()["updated"] == ["llm_model"]

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["llm_model"]["value"] == "changed/model"
    assert body["llm_model"]["overridden"] is True


def test_matching_model_is_a_plain_unmasked_string_that_round_trips(admin_client):
    """Same shape as insights_model: not a secret, blank by default (falls
    back to llm_model in matching.rank_sync, not asserted here)."""
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["matching_model"]["is_secret"] is False
    assert body["matching_model"]["value"] == ""

    resp = admin_client.put(
        "/api/settings", json={"values": {"matching_model": "cheap/matcher"}}
    )
    assert resp.status_code == 200
    assert resp.json()["updated"] == ["matching_model"]

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["matching_model"]["value"] == "cheap/matcher"
    assert body["matching_model"]["overridden"] is True


def test_embedding_enabled_round_trips_as_a_bool_and_defaults_off(admin_client):
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["embedding_enabled"]["value"] is False
    assert body["embedding_enabled"]["type"] == "bool"

    admin_client.put("/api/settings", json={"values": {"embedding_enabled": True}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["embedding_enabled"]["value"] is True


def test_embedding_api_key_is_masked_like_every_other_secret(admin_client, isolated_settings):
    admin_client.put(
        "/api/settings", json={"values": {"embedding_api_key": "sk-embedding-real"}}
    )

    shown = admin_client.get("/api/settings").json()["settings"]["embedding_api_key"]
    assert shown["is_secret"] is True
    assert shown["value"].startswith("••••")
    assert "sk-embedding-real" not in shown["value"]

    # And the masked round-trip convention holds for it too.
    admin_client.put("/api/settings", json={"values": {"embedding_api_key": shown["value"]}})
    with get_conn(isolated_settings.db_path) as conn:
        stored = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'embedding_api_key'"
        ).fetchone()[0]
    assert stored == "sk-embedding-real"


def test_embedding_min_score_round_trips_as_a_float(admin_client):
    admin_client.put("/api/settings", json={"values": {"embedding_min_score": 0.5}})
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["embedding_min_score"]["value"] == 0.5
    assert body["embedding_min_score"]["type"] == "float"


def test_types_survive_the_round_trip(admin_client):
    admin_client.put(
        "/api/settings",
        json={
            "values": {
                "llm_timeout_sec": 120,
                "embedding_min_score": 0.7,
                "llm_ssl_verify": False,
            }
        },
    )
    body = admin_client.get("/api/settings").json()["settings"]
    assert body["llm_timeout_sec"]["value"] == 120
    assert body["embedding_min_score"]["value"] == 0.7
    assert body["llm_ssl_verify"]["value"] is False


def test_a_masked_secret_sent_back_unchanged_is_ignored(admin_client, isolated_settings):
    """The UI round-trips what it was shown; that must not overwrite the key."""
    admin_client.put("/api/settings", json={"values": {"llm_api_key": "sk-real-key"}})

    shown = admin_client.get("/api/settings").json()["settings"]["llm_api_key"]["value"]
    admin_client.put("/api/settings", json={"values": {"llm_api_key": shown}})

    with get_conn(isolated_settings.db_path) as conn:
        stored = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'llm_api_key'"
        ).fetchone()[0]
    assert stored == "sk-real-key"


def test_a_masked_web_search_key_sent_back_unchanged_is_ignored(admin_client, isolated_settings):
    admin_client.put("/api/settings", json={"values": {"web_search_api_key": "sk-real-search-key"}})

    shown = admin_client.get("/api/settings").json()["settings"]["web_search_api_key"]["value"]
    admin_client.put("/api/settings", json={"values": {"web_search_api_key": shown}})

    with get_conn(isolated_settings.db_path) as conn:
        stored = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'web_search_api_key'"
        ).fetchone()[0]
    assert stored == "sk-real-search-key"


def test_clearing_a_setting_falls_back_to_the_env_default(admin_client, isolated_settings):
    admin_client.put("/api/settings", json={"values": {"llm_model": "temp/model"}})
    admin_client.put("/api/settings", json={"values": {"llm_model": ""}})

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["llm_model"]["value"] == isolated_settings.llm_model


def test_live_caption_backends_keep_independent_settings_across_switches(admin_client):
    """Each of the three live-caption backends owns its own url/api_key/model
    now (see config.RUNTIME_KEYS) -- switching live_caption_backend and back
    must not touch any of them, unlike the old shared
    live_caption_model/live_stt_url/diarization_url* setup this replaced."""
    admin_client.put(
        "/api/settings",
        json={
            "values": {
                "live_caption_backend": "live_stt",
                "live_caption_live_stt_url": "livestt-host:4030",
                "live_caption_live_stt_model": "realtime_eou_120m-v1",
                "live_caption_realtime_url": "wss://realtime-host/v1/realtime",
                "live_caption_realtime_model": "lfm2.5-audio-1.5b-realtime",
                "live_caption_transcriptions_url": "http://transcriptions-host/v1/audio/transcriptions",
                "live_caption_transcriptions_model": "whisper-large-turbo-q8_0",
            }
        },
    )

    admin_client.put("/api/settings", json={"values": {"live_caption_backend": "realtime"}})
    admin_client.put("/api/settings", json={"values": {"live_caption_backend": "transcriptions"}})
    admin_client.put("/api/settings", json={"values": {"live_caption_backend": "live_stt"}})

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["live_caption_live_stt_url"]["value"] == "livestt-host:4030"
    assert body["live_caption_live_stt_model"]["value"] == "realtime_eou_120m-v1"
    assert body["live_caption_realtime_url"]["value"] == "wss://realtime-host/v1/realtime"
    assert body["live_caption_realtime_model"]["value"] == "lfm2.5-audio-1.5b-realtime"
    assert (
        body["live_caption_transcriptions_url"]["value"]
        == "http://transcriptions-host/v1/audio/transcriptions"
    )
    assert body["live_caption_transcriptions_model"]["value"] == "whisper-large-turbo-q8_0"


def test_a_json_list_setting_round_trips(admin_client):
    resp = admin_client.put(
        "/api/settings",
        json={"values": {"llm_chat_models": ["model/a", "model/b"]}},
    )
    assert resp.status_code == 200, resp.text

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["llm_chat_models"]["value"] == ["model/a", "model/b"]
    assert body["llm_chat_models"]["overridden"] is True


def test_a_json_setting_rejects_a_non_list_value(admin_client):
    resp = admin_client.put(
        "/api/settings", json={"values": {"llm_chat_models": "not-a-list"}}
    )
    assert resp.status_code == 400
    assert "llm_chat_models" in resp.json()["error"]["message"]


def test_clearing_a_json_setting_falls_back_to_the_empty_default(admin_client):
    admin_client.put("/api/settings", json={"values": {"llm_chat_models": ["a"]}})
    admin_client.put("/api/settings", json={"values": {"llm_chat_models": None}})

    body = admin_client.get("/api/settings").json()["settings"]
    assert body["llm_chat_models"]["value"] == []


def test_unknown_keys_are_rejected(admin_client):
    resp = admin_client.put("/api/settings", json={"values": {"rm_rf_slash": "yes"}})
    assert resp.status_code == 400
    assert "Unknown setting" in resp.json()["error"]["message"]


def test_only_admins_can_write_settings(user_client):
    assert user_client.put(
        "/api/settings", json={"values": {"llm_model": "x"}}
    ).status_code == 403


def test_any_user_can_read_settings(user_client):
    assert user_client.get("/api/settings").status_code == 200


# --------------------------------------------------------------------------- #
# Enabled chat models
# --------------------------------------------------------------------------- #


def test_chat_models_endpoint_always_includes_the_default(user_client):
    body = user_client.get("/api/llm/chat-models").json()
    settings = user_client.get("/api/settings").json()["settings"]
    assert body["models"][0] == settings["llm_model"]["value"]


def test_chat_models_endpoint_includes_configured_extras(admin_client):
    admin_client.put(
        "/api/settings", json={"values": {"llm_chat_models": ["extra/model"]}}
    )
    body = admin_client.get("/api/llm/chat-models").json()
    assert "extra/model" in body["models"]


def test_chat_models_endpoint_returns_options_with_display_names(admin_client):
    admin_client.put(
        "/api/settings",
        json={
            "values": {
                "llm_chat_models": [
                    '"OpenAI GPT 5.5"=cx/gpt-5.5-low',
                    '"OpenAI GPT 6 Astra"=cx/gpt-6-astra',
                ]
            }
        },
    )
    body = admin_client.get("/api/llm/chat-models").json()
    assert "cx/gpt-5.5-low" in body["models"]
    assert "cx/gpt-6-astra" in body["models"]

    options = body["options"]
    assert any(
        opt["id"] == "cx/gpt-5.5-low" and opt["name"] == "OpenAI GPT 5.5"
        for opt in options
    )
    assert any(
        opt["id"] == "cx/gpt-6-astra" and opt["name"] == "OpenAI GPT 6 Astra"
        for opt in options
    )


def test_chat_models_endpoint_requires_login(client):
    assert client.get("/api/llm/chat-models").status_code == 401


# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #


def test_prompts_are_listed(user_client):
    names = [p["name"] for p in user_client.get("/api/prompts").json()]
    assert "summary_prompt" in names


def test_a_prompt_can_be_read_in_full(user_client):
    body = user_client.get("/api/prompts/summary_prompt").json()
    assert "{{transcript}}" in body["body"]
    assert body["system"]
    assert body["required_placeholders"] == ["transcript"]
    assert len(body["sha256"]) == 64


def test_an_unknown_prompt_is_404(user_client):
    assert user_client.get("/api/prompts/nope").status_code == 404


def test_only_admins_can_edit_a_prompt(user_client):
    body = user_client.get("/api/prompts/summary_prompt").json()["body"]
    assert user_client.put(
        "/api/prompts/summary_prompt", json={"body": body}
    ).status_code == 403


@pytest.fixture
def restore_prompt():
    """Edit the real shipped file, then put it back."""
    from app.services import prompts as prompts_svc

    original = prompts_svc.load("summary_prompt").body
    yield
    path = prompts_svc.PROMPT_DIR / "summary_prompt.md"
    path.write_text(original, encoding="utf-8")
    backup = prompts_svc.PROMPT_DIR / "summary_prompt.md.bak"
    backup.unlink(missing_ok=True)


def test_editing_a_prompt_changes_its_hash(admin_client, restore_prompt):
    before = admin_client.get("/api/prompts/summary_prompt").json()
    edited = before["body"].replace("version: 1", "version: 2")

    resp = admin_client.put("/api/prompts/summary_prompt", json={"body": edited})
    assert resp.status_code == 200
    assert resp.json()["sha256"] != before["sha256"]
    assert resp.json()["version"] == "2"


def test_removing_the_transcript_placeholder_is_refused(admin_client, restore_prompt):
    before = admin_client.get("/api/prompts/summary_prompt").json()
    broken = before["body"].replace("{{transcript}}", "")

    resp = admin_client.put("/api/prompts/summary_prompt", json={"body": broken})
    assert resp.status_code == 400
    assert "transcript" in resp.json()["error"]["message"]

    # The good version must survive the rejected save.
    after = admin_client.get("/api/prompts/summary_prompt").json()
    assert after["sha256"] == before["sha256"]


# MCP server configuration moved to per-user integrations; those endpoints
# are covered by tests/test_integrations_api.py.
