"""Shared pieces for the product questions evals: settings, Bedrock judge models,
the knowledge base, the product node, and scoring with ragas.

Used by build_golden_set.py and run_product_eval.py. Runs in plain Python, so the MCP
client can use asyncio.run() directly (the notebook needs a workaround for Jupyter).
"""

import json
import logging
import sys
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(__file__).with_name("product_eval_config.json")
KB_DIR = ROOT / "data/knowledge-base"
AGENTS_DIR = ROOT / "services/agents"

if str(AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(AGENTS_DIR))

import agent

# The MCP library warns on every call because AgentCore Runtime rejects session DELETE.
logging.getLogger("mcp").setLevel(logging.ERROR)
logging.getLogger("langchain_aws").setLevel(logging.WARNING)

from langchain_aws import BedrockEmbeddings, ChatBedrockConverse
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms.base import LangchainLLMWrapper as _BaseLangchainLLMWrapper

METRIC_NAMES = ["faithfulness", "answer_relevancy", "context_recall", "factual_correctness"]


def load_config() -> dict[str, Any]:
    return json.loads(CONFIG_PATH.read_text())


def resolve(path: str) -> Path:
    """Paths in the config are relative to the repo root."""
    return ROOT / path


class BedrockLLMWrapper(_BaseLangchainLLMWrapper):
    """Ragas' finish check only knows OpenAI-style stop reasons. Bedrock reports a normal
    end as "end_turn", so every complete answer looked unfinished. Use the normalized
    reason that langchain_aws adds instead."""

    def is_finished(self, response) -> bool:
        for generations in response.generations:
            for generation in generations:
                message = getattr(generation, "message", None)
                reason = (message.response_metadata if message else {}).get("normalized_finish_reason")
                if reason is not None and reason != "stop":
                    return False
        return True


def judge_models(config: dict[str, Any]) -> tuple[BedrockLLMWrapper, LangchainEmbeddingsWrapper]:
    """The Bedrock model that generates the test set and judges the answers, and the embeddings."""
    llm = BedrockLLMWrapper(
        ChatBedrockConverse(
            model=config["judge_model"],
            region_name=agent.SETTINGS.region,
            temperature=0,
            max_tokens=2048,
        )
    )
    embeddings = LangchainEmbeddingsWrapper(
        BedrockEmbeddings(model_id=config["embedding_model"], region_name=agent.SETTINGS.region)
    )
    return llm, embeddings


def load_kb_docs() -> list[Document]:
    """The knowledge base Markdown files, one document per file, named by file name."""
    return [
        Document(page_content=path.read_text(encoding="utf-8"), metadata={"source": path.name})
        for path in sorted(KB_DIR.rglob("*.md"))
    ]


def answer_question(question: str) -> tuple[str, list[str]]:
    """Run the product node on one question.

    Returns the answer without the "Sources:" line, and the passages the node retrieved.
    The passages are recorded from the node's own search, so the knowledge base is searched once.
    """
    rag = agent._rag_client()
    retrieved: list = []
    original_search = rag.search

    def recording_search(query, top_k):
        passages = original_search(query, top_k)
        retrieved.extend(passages)
        return passages

    rag.search = recording_search
    try:
        state = {
            "messages": [HumanMessage(question)],
            "pending_intents": ["product"],
            "product_sources": [],
            "escalation": None,
        }
        reply = str(agent.product_questions(state)["messages"][0].content)
    finally:
        rag.search = original_search

    answer = reply.split("\n\nSources:")[0].strip()
    return answer, [p["passage"] for p in retrieved]


def run_product_node(questions: list[str]) -> pd.DataFrame:
    """Answer each question with the product node. Columns: user_input, response, retrieved_contexts."""
    rows = []
    for i, question in enumerate(questions, start=1):
        answer, contexts = answer_question(question)
        rows.append({"user_input": question, "response": answer, "retrieved_contexts": contexts})
        print(f"[{i}/{len(questions)}] {question[:70]}", flush=True)
    return pd.DataFrame(rows)


def score_answers(df: pd.DataFrame, config: dict[str, Any]) -> pd.DataFrame:
    """Add one column per metric in METRIC_NAMES. Needs user_input, response,
    retrieved_contexts and reference columns."""
    from ragas import EvaluationDataset, evaluate
    from ragas.metrics import (
        FactualCorrectness,
        Faithfulness,
        LLMContextRecall,
        ResponseRelevancy,
    )
    from ragas.run_config import RunConfig

    llm, embeddings = judge_models(config)
    metrics = [Faithfulness(), ResponseRelevancy(), LLMContextRecall(), FactualCorrectness()]
    dataset = EvaluationDataset.from_pandas(
        df[["user_input", "response", "retrieved_contexts", "reference"]]
    )
    run_config = RunConfig(
        max_workers=config["max_workers"],
        max_retries=config["max_retries"],
        max_wait=config["max_wait"],
        timeout=config["timeout"],
    )
    result = evaluate(
        dataset, metrics=metrics, llm=llm, embeddings=embeddings, run_config=run_config
    )
    scores = result.to_pandas()
    # Ragas names some columns with their settings, e.g. "factual_correctness(mode=f1)".
    columns = {
        m.name: next(c for c in scores.columns if c == m.name or c.startswith(f"{m.name}("))
        for m in metrics
    }
    out = df.copy()
    for name, column in columns.items():
        out[name] = scores[column].values
    return out


def mean_scores(scored: pd.DataFrame) -> dict[str, float]:
    """The mean of each metric over the questions that were scored."""
    return {name: float(scored[name].dropna().mean()) for name in METRIC_NAMES}
