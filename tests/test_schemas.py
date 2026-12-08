import pytest
from pydantic import ValidationError

from app.config import MODES, Settings, settings_valid
from app.context import CostLedger
from app.schemas import Candidate


def test_ledger_sums_by_stage_and_backend():
    led = CostLedger()
    led.add("verify", "m", "openrouter", 1.25, 1000, 100, 2.0)
    led.add("defects", "m", "google", 0.75, 10, 10, 1.0)
    assert led.total_usd() == pytest.approx(2.0)
    assert led.by_backend() == {"openrouter": pytest.approx(1.25), "google": pytest.approx(0.75)}
    assert led.by_stage() == {"verify": pytest.approx(1.25), "defects": pytest.approx(0.75)}


def test_candidate_rejects_unknown_category():
    with pytest.raises(ValidationError):
        Candidate(id="a", lane="defect", category="Glitch", shot=0, claim="x")


def test_modes_never_self_verify():
    for m in MODES.values():
        proposers = {m.map_model, m.sheet_model, m.critic_model, m.viewer_model, m.propose_model}
        assert m.verify_model.startswith("anthropic/")
        assert m.av_verify_model not in proposers


def test_native_needs_google():
    assert not settings_valid(Settings(backend="openrouter", defect_strategy="native"))
    assert settings_valid(Settings(backend="google", defect_strategy="native"))
