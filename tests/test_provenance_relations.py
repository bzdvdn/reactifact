"""Provenance relation registry, typed refs, validation and audit defaults."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel
from reactifact import (
    DERIVED_FROM,
    SUPPORTED_BY,
    Artifact,
    Context,
    Effects,
    Flow,
    Linked,
    Patch,
    ValidationError,
    register_relation,
)
from reactifact.audit import build_report
from reactifact.provenance import (
    RelationSpec,
    UnknownRelationError,
    default_relations,
    get_relation,
    is_known_relation,
    registered_relations,
    relation_name,
    validate_relation,
)


class Seed(BaseModel):
    text: str


class Evidence(BaseModel):
    text: str


class Answer(BaseModel):
    text: str


def test_core_relations_are_known_and_registry_exposes_specs() -> None:
    supported = get_relation(SUPPORTED_BY)
    assert supported is not None
    assert supported.name == "supported_by"
    assert supported.include_in_audit is True
    assert relation_name(SUPPORTED_BY) == "supported_by"
    assert relation_name(DERIVED_FROM) == "derived_from"
    assert is_known_relation("supported_by") is True
    assert is_known_relation("definitely_unregistered_core_test") is False
    assert "supported_by" in default_relations()
    assert {"supported_by", "derived_from", "calculated_from"} <= set(
        default_relations()
    )
    assert any(spec.name == "supported_by" for spec in registered_relations())
    assert validate_relation(SUPPORTED_BY) == "supported_by"
    with pytest.raises(UnknownRelationError, match="unknown provenance relation"):
        validate_relation("definitely_unknown_relation_test")


def test_register_relation_typed_spec_aliases_and_errors() -> None:
    spec = register_relation(
        "refund_of_test",
        description="refund decision derived from an order",
        include_in_audit=True,
        aliases=("refunded_from_test",),
    )
    assert isinstance(spec, RelationSpec)
    assert str(spec) == "refund_of_test"
    assert relation_name(spec) == "refund_of_test"
    assert get_relation("refund_of_test") is spec
    assert get_relation("refunded_from_test") is spec
    assert is_known_relation(spec) is True
    assert "refund_of_test" in default_relations()
    assert "refunded_from_test" in default_relations()
    assert validate_relation(spec) == "refund_of_test"
    # Idempotent re-registration of the exact same spec is allowed.
    assert (
        register_relation(
            "refund_of_test",
            description="refund decision derived from an order",
            include_in_audit=True,
            aliases=("refunded_from_test",),
        )
        is spec
    )

    no_audit = register_relation("metadata_only_test", include_in_audit=False)
    assert "metadata_only_test" not in default_relations()
    assert is_known_relation(no_audit) is True

    with pytest.raises(ValueError, match="lower snake_case"):
        register_relation("Bad-Name")
    with pytest.raises(ValueError, match="lower snake_case"):
        register_relation("valid_name_test", aliases=("Bad-Alias",))
    with pytest.raises(ValueError, match="core relation"):
        register_relation("supported_by")
    with pytest.raises(ValueError, match="core relation"):
        register_relation("alias_core_test", aliases=("derived_from",))
    with pytest.raises(ValueError, match="already registered"):
        register_relation("refund_of_test", description="different description")
    with pytest.raises(ValueError, match="already registered"):
        register_relation("alias_conflict_test", aliases=("refund_of_test",))
    with pytest.raises(ValueError, match="duplicates its name"):
        register_relation("self_alias_test", aliases=("self_alias_test",))


def test_relation_spec_accepted_by_linked_effects_context_patch_and_flow() -> None:
    spec = register_relation("custom_link_test", include_in_audit=True)
    context = Context()
    seed_artifact = context.create(Seed(text="hello"), id="seed:1")
    evidence_artifact = context.create(Evidence(text="proof"), id="evidence:1")
    linked = context.link(seed_artifact.id, spec, evidence_artifact.id)
    assert linked.relation == "custom_link_test"
    assert context.relations(relation=spec) == [linked]
    assert context.related(seed_artifact.id, relation=spec) == [evidence_artifact]
    assert context.incoming(evidence_artifact.id, relation=spec) == [linked]
    assert context.why(seed_artifact.id, relations=[spec])[0].relation == (
        "custom_link_test"
    )
    assert context.unlink(seed_artifact.id, spec, evidence_artifact.id) == 1

    effects = Effects(context)
    effects.link(seed_artifact.id, spec, evidence_artifact.id)
    assert effects.operations[-1].relation == "custom_link_test"  # type: ignore[union-attr]
    patch = Patch().link(seed_artifact.id, spec, evidence_artifact.id)
    assert patch.operations[-1].relation == "custom_link_test"  # type: ignore[union-attr]

    def make_evidence(seed: Seed) -> Evidence:
        return Evidence(text=seed.text.upper())

    def make_answer(evidence: Artifact[Evidence]) -> Linked[Artifact[Answer]]:
        return Linked(
            Artifact(Answer(text=evidence.data.text), id="answer:1"),
            links=((spec, evidence),),
        )

    flow = Flow("custom-relation")
    seed_port = flow.input(Seed)
    evidence_node = flow.node(
        make_evidence,
        inputs={"seed": seed_port},
        name="evidence",
        provenance=None,
    )
    answer_node = flow.node(
        make_answer,
        inputs={"evidence": evidence_node},
        name="answer",
        provenance=None,
    )
    flow.output(answer_node)
    result = flow.run(Seed(text="hello"))
    answer_artifact = result.latest(Answer)
    evidence_artifact = result.latest(Evidence)
    assert answer_artifact is not None and evidence_artifact is not None
    relations = result.context.relations(source_id=answer_artifact.id)
    assert [(rel.relation, rel.target_id) for rel in relations] == [
        ("custom_link_test", evidence_artifact.id)
    ]
    report = build_report(result.context, answer_artifact)
    assert any(entry.data_type == "Evidence" for entry in report.provenance)
    assert any(rel[1] == "custom_link_test" for rel in report.relations)


def test_audit_default_follows_registered_audit_relations_only() -> None:
    audit_spec = register_relation("audit_follow_test", include_in_audit=True)
    private_spec = register_relation("not_for_audit_test", include_in_audit=False)
    context = Context()
    answer = context.create(Answer(text="a"), id="answer:1")
    evidence1 = context.create(Evidence(text="e1"), id="evidence:1")
    evidence2 = context.create(Evidence(text="e2"), id="evidence:2")
    context.link(answer.id, audit_spec, evidence1.id)
    context.link(answer.id, private_spec, evidence2.id)
    report = build_report(context, answer)
    assert any(entry.artifact_id == evidence1.id for entry in report.provenance)
    assert not any(entry.artifact_id == evidence2.id for entry in report.provenance)
    explicit = build_report(context, answer, relations=[private_spec])
    assert any(entry.artifact_id == evidence2.id for entry in explicit.provenance)
    assert not any(entry.artifact_id == evidence1.id for entry in explicit.provenance)


def test_unregistered_relations_warn_in_validate_and_strict_compile_errors() -> None:
    def make_answer(seed: Seed) -> Answer:
        return Answer(text=seed.text)

    flow = Flow("unregistered")
    seed_port = flow.input(Seed)
    out = flow.node(
        make_answer,
        inputs={"seed": seed_port},
        name="answer",
        provenance="unregistered_typo_test",
    )
    flow.output(out)
    report = flow.validate()
    issues = [issue for issue in report.issues if issue.code == "unregistered_relation"]
    assert len(issues) == 1
    assert issues[0].severity == "warning"
    assert issues[0].detail["relation"] == "unregistered_typo_test"
    assert "unregistered_typo_test" in issues[0].message
    with pytest.raises(ValidationError) as caught:
        flow.compile(strict=True)
    assert any(
        issue.code == "unregistered_relation" for issue in caught.value.report.issues
    )

    register_relation("unregistered_typo_test", include_in_audit=False)
    assert not any(
        issue.code == "unregistered_relation" for issue in flow.validate().issues
    )

    strict_flow = Flow("unregistered-strict")
    seed2 = strict_flow.input(Seed)
    out2 = strict_flow.node(
        make_answer,
        inputs={"seed": seed2},
        name="answer",
        provenance="still_unregistered_test",
    )
    strict_flow.output(out2)
    with pytest.raises(ValidationError):
        strict_flow.compile(strict=True)


def test_dynamic_unregistered_relation_records_trace_decision() -> None:
    def make_answer(seed: Seed) -> Linked[Artifact[Answer]]:
        return Linked(
            Artifact(Answer(text=seed.text), id="answer:dynamic"),
            links=(("dynamic_typo_test", "seed:dynamic"),),
        )

    flow = Flow("dynamic")
    seed_port = flow.input(Seed)
    out = flow.node(
        make_answer,
        inputs={"seed": seed_port},
        name="answer",
        provenance=None,
    )
    flow.output(out)
    result = flow.compile(traces=True).run_context(_seeded_context())
    trace = asyncio.run(result.trace())
    assert trace is not None
    decisions = [
        decision
        for decision in trace.decisions
        if decision.code == "unregistered_relation"
    ]
    assert decisions
    assert decisions[0].detail["relation"] == "dynamic_typo_test"


def _seeded_context() -> Context:
    context = Context()
    context.create(Seed(text="hello"), id="seed:dynamic")
    return context
