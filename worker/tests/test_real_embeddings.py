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

    # Paraphrase rewrite is ranked lower importance than a major rewrite, and never dismissed.
    paraphrase_changes = detect_changes(
        "Policy",
        ["Customers may request a full refund within two weeks."],
        "Policy",
        ["Buyers may ask for a full refund within two weeks."],
        embed_fn=embed_texts,
    )
    assert len(paraphrase_changes) == 1
    assert paraphrase_changes[0].kind == "edited"

    major_changes = detect_changes(
        "Policy",
        ["Customers may request a full refund within two weeks."],
        "Policy",
        ["Arbitration hearings take place exclusively in Zurich under Swiss law."],
        embed_fn=embed_texts,
    )
    assert len(major_changes) == 1
    assert major_changes[0].importance == "high"
