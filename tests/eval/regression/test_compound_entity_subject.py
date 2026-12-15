"""Compound subjects must remain discoverable through bare name parameters."""
from ..capability import test_entity_reachability as evaluator


def test_bare_name_maps_the_whole_compound_subject(monkeypatch):
    monkeypatch.setattr(evaluator, "ENTITY_WORDS", {"vs": ("virtual_service", "vs")})
    assert evaluator._entity_of("name", "get_virtual_service_status") == "vs"
    assert evaluator._entity_of("name", "set_virtual_service_enabled") == "vs"
    assert evaluator._entity_of("name", "get_unrelated_status") is None
