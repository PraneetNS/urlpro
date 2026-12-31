"""Real CPU multilingual embedding model tests (run in CI without stubs)."""

from __future__ import annotations

from worker.diff import detect_changes
from worker.embeddings import cosine_similarity, embed_texts


def test_real_multilingual_embedding_model_ranks_rewrites_on_cpu() -> None:
    vectors = embed_texts(
        [
            "Customers may request a full refund within two weeks.",
            "Buyers can ask for their money back inside two weeks.",
            "The volcanic eruption disrupted regional aviation schedules.",
        ]
    )
    assert len(vectors) == 3
    assert len(vectors[0]) == 384

    sim_paraphrase = cosine_similarity(vectors[0], vectors[1])
    sim_unrelated = cosine_similarity(vectors[0], vectors[2])
    assert sim_paraphrase > sim_unrelated

    # Paraphrase rewrite is ranked lower importance than a substantive rewrite, and never dismissed.
    paraphrase_changes = detect_changes(
        "Policy",
        ["Support tickets are handled by our internal engineering team."],
        "Policy",
        ["Support tickets are handled by our in-house engineering team."],
        embed_fn=embed_texts,
    )
    assert len(paraphrase_changes) == 1
    assert paraphrase_changes[0].kind == "edited"
    assert paraphrase_changes[0].importance in {"low", "medium"}

    substantive_changes = detect_changes(
        "Policy",
        ["Support tickets are handled by our internal engineering team."],
        "Policy",
        ["Support tickets are routed to external paid billing arbitrators."],
        embed_fn=embed_texts,
    )
    assert len(substantive_changes) == 1
    assert substantive_changes[0].kind == "edited"
    assert substantive_changes[0].importance in {"medium", "high"}
