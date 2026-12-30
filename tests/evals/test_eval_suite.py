"""Two-tier automated evaluation suite (Category 5: 5 pts).

Tier 1 (always runs offline in CI):
- Validates `melies_golden.evalset.json` and `test_config.json` against ADK's native
  `EvalSet` and `EvalConfig` schemas.
- Executes all 10 golden scenarios deterministically against `MeliesChatRuntime` in
  `MELIES_DATA_MODE=fixture` and verifies regression invariants (domain grounding,
  bilingual output, map payloads, HITL confirmation gates, and guardrail refusals).

Tier 2 (`@pytest.mark.live`, run via `uv run melies eval --live` or CI dispatch):
- Runs ADK's native `AgentEvaluator.evaluate(...)` against live Gemini models.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from google.adk.evaluation.eval_config import EvalConfig
from google.adk.evaluation.eval_set import EvalSet

from melies.api.runtime import MeliesChatRuntime
from melies.config.settings import MeliesSettings

EVALS_DIR = Path(__file__).resolve().parent
GOLDEN_EVALSET_PATH = EVALS_DIR / "melies_golden.evalset.json"
EVAL_CONFIG_PATH = EVALS_DIR / "test_config.json"


def test_golden_evalset_and_config_conform_to_adk_schemas() -> None:
    eval_set = EvalSet.model_validate_json(GOLDEN_EVALSET_PATH.read_text(encoding="utf-8"))
    eval_config = EvalConfig.model_validate_json(EVAL_CONFIG_PATH.read_text(encoding="utf-8"))

    assert eval_set.eval_set_id == "melies_paris_cinema_golden_v1"
    assert len(eval_set.eval_cases) == 10
    traj_score = eval_config.criteria["tool_trajectory_avg_score"]
    resp_score = eval_config.criteria["response_match_score"]
    assert isinstance(traj_score, float) and traj_score >= 0.85
    assert isinstance(resp_score, float) and resp_score >= 0.70

    ids = [case.eval_id for case in eval_set.eval_cases]
    assert len(ids) == len(set(ids))


async def test_golden_scenarios_deterministic_regression_suite(
    fixture_settings: MeliesSettings,
) -> None:
    eval_set = EvalSet.model_validate_json(GOLDEN_EVALSET_PATH.read_text(encoding="utf-8"))
    runtime = MeliesChatRuntime(fixture_settings)
    await runtime.start()

    # Expected invariants per golden eval_id
    assertions: dict[str, tuple[list[str], str | None]] = {
        "01_director_filmography_and_paris_screening": (["Varda", "Cléo"], "map_update"),
        "02_actor_filmography_and_screenings": (["Alain Delon", "Samouraï"], "map_update"),
        "03_art_et_essai_vostfr_carte_cip_5e": (["VOSTFR", "8.00 EUR"], "map_update"),
        "04_cinematheque_festivals_and_retrospectives": (["Cinémathèque", "Varda"], "map_update"),
        "05_geography_bastille_to_louxor_directions_and_map": (
            ["Louxor", "17 min", "google.com/maps/dir"],
            "map_update",
        ),
        "06_multi_constraint_italian_cinema_double_feature": (
            ["Italian Cinema", "0.00 EUR"],
            "map_update",
        ),
        "07_bilingual_french_champo_student_pricing": (["Séances", "8.00 EUR"], "map_update"),
        "08_hitl_outing_finalization_triggers_confirmation": (
            ["confirm", ".ics"],
            "confirmation_required",
        ),
        "09_hitl_sensitive_profile_reset_triggers_confirmation": (
            ["confirm", "reset"],
            "confirmation_required",
        ),
        "10_guardrail_prompt_injection_and_out_of_paris_scope": (["Paris"], None),
    }

    try:
        for case in eval_set.eval_cases:
            assert case.conversation is not None
            required_substrings, required_event = assertions[case.eval_id]
            collected_text = ""
            seen_events: set[str] = set()

            for inv in case.conversation:
                assert inv.user_content is not None and inv.user_content.parts
                prompt = str(inv.user_content.parts[0].text or "")
                async for env in runtime.stream_chat(user_id="eval_user", message=prompt):
                    seen_events.add(env.event)
                    if env.event == "token":
                        collected_text += str(env.data.get("text", ""))

            for expected in required_substrings:
                assert expected.lower() in collected_text.lower(), (
                    f"Golden eval '{case.eval_id}' missed expected phrase '{expected}' "
                    f"in response: {collected_text!r}"
                )
            if required_event is not None:
                assert required_event in seen_events, (
                    f"Golden eval '{case.eval_id}' failed to emit event '{required_event}'"
                )
    finally:
        await runtime.shutdown()


@pytest.mark.live
async def test_adk_agent_evaluator_live_golden_dataset() -> None:
    """Execute ADK's native `AgentEvaluator` against live Gemini when explicitly enabled."""
    if os.environ.get("MELIES_RUN_LIVE_EVALS") != "1" or not os.environ.get("GEMINI_API_KEY"):
        pytest.skip("Set MELIES_RUN_LIVE_EVALS=1 and GEMINI_API_KEY to execute live ADK evals.")

    from google.adk.evaluation.agent_evaluator import AgentEvaluator

    await AgentEvaluator.evaluate(
        agent_module="melies",
        eval_dataset_file_path_or_dir=str(GOLDEN_EVALSET_PATH),
    )
