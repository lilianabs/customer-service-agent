"""Build the frozen golden set for the product questions regression check.

Run this once, and again only when the knowledge base changes. Every regression run
scores the same saved questions, so scores can be compared with the baseline:

    uv run --group notebook python evals/rag/build_golden_set.py

It makes Bedrock calls: the transforms, the test set generation and the review of the
questions. The same steps as notebooks/05_product_questions_ragas_eval.ipynb.
"""

import argparse
import time

from ragas.run_config import RunConfig
from ragas.testset import TestsetGenerator
from ragas.testset.graph import KnowledgeGraph, Node, NodeType
from ragas.testset.synthesizers import SingleHopSpecificQuerySynthesizer
from ragas.testset.transforms import (
    CosineSimilarityBuilder,
    EmbeddingExtractor,
    HeadlinesExtractor,
    HeadlineSplitter,
    KeyphrasesExtractor,
    SummaryExtractor,
    apply_transforms,
)
from ragas_common import (
    judge_models,
    load_config,
    load_kb_docs,
    resolve,
)


def build_graph(docs, llm, embeddings):
    """The knowledge graph with the transforms the notebook uses."""
    kg = KnowledgeGraph(
        nodes=[
            Node(
                type=NodeType.DOCUMENT,
                properties={"page_content": d.page_content, "document_metadata": d.metadata},
            )
            for d in docs
        ]
    )
    is_document = lambda node: node.type == NodeType.DOCUMENT
    transforms = [
        HeadlinesExtractor(llm=llm, max_num=20),
        HeadlineSplitter(max_tokens=1500),
        KeyphrasesExtractor(llm=llm),
        SummaryExtractor(llm=llm, filter_nodes=is_document),
        EmbeddingExtractor(
            embedding_model=embeddings,
            property_name="summary_embedding",
            embed_property_name="summary",
            filter_nodes=is_document,
        ),
        CosineSimilarityBuilder(
            property_name="summary_embedding",
            new_property_name="summary_similarity",
            threshold=0.3,  # the short documents score lower than ragas' default of 0.5
            filter_nodes=is_document,
        ),
    ]
    run_config = RunConfig(max_workers=2, max_retries=10, max_wait=60, timeout=120)
    apply_transforms(kg, transforms=transforms, run_config=run_config)
    return kg


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, help="number of questions (default: testset_size in the config)")
    args = parser.parse_args()

    config = load_config()
    size = args.size or config["testset_size"]
    output = resolve(config["golden_set_path"])

    started = time.time()
    llm, embeddings = judge_models(config)
    docs = load_kb_docs()
    print(f"{len(docs)} knowledge base documents", flush=True)

    kg = build_graph(docs, llm, embeddings)
    print(f"graph ready in {time.time() - started:.0f}s", flush=True)

    # Single-hop questions only: the multi-hop synthesizers need entities and links that
    # this graph doesn't have. The single-hop synthesizer reads keyphrases instead.
    query_distribution = [
        (SingleHopSpecificQuerySynthesizer(llm=llm, property_name="keyphrases"), 1.0),
    ]
    generator = TestsetGenerator(llm=llm, embedding_model=embeddings, knowledge_graph=kg)
    run_config = RunConfig(max_workers=2, max_retries=10, max_wait=60, timeout=120)
    testset = generator.generate(
        testset_size=size, query_distribution=query_distribution, run_config=run_config
    ).to_pandas()

    golden = testset[["user_input", "reference", "reference_contexts", "synthesizer_name"]]
    output.parent.mkdir(parents=True, exist_ok=True)
    golden.to_csv(output, index=False)
    print(f"saved {len(golden)} questions (asked for {size}) to {output}", flush=True)
    if len(golden) < size:
        print("fewer questions than asked: the generator skipped some; rerun to try again", flush=True)
    print(f"done in {time.time() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()
