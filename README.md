# customer-service-agent

## Contents

- [Configuration](#configuration)
- [Infrastructure](#infrastructure)
  - [Create Infrastructure](#create-infrastructure)
  - [Destroy Infrastructure](#destroy-infrastructure)
  - [RAG v0 knowledge base](#rag-v0-knowledge-base)
- [Tests](#tests)
- [RAG regression check](#rag-regression-check)
- [Known issues](#known-issues)
  - [A message with a product question and a refund request fails in the refunds branch](#a-message-with-a-product-question-and-a-refund-request-fails-in-the-refunds-branch)
- [Frontend](#frontend)
- [Notebooks](#notebooks)

## Configuration

Global configuration is stored in `config.json` and can be accessed by shell scripts and Python modules.

**File locations:**
- `config.json` — project configuration (committed to git)
- `.env.example` — template for environment variables
- `.env` / `.env.local` — local environment variables (excluded from git, for secrets)

To use custom configuration:
1. Copy `.env.example` to `.env` and update as needed
2. Edit `config.json` for project-level settings

**Using config in Python:**
```python
from config import get_aws_region, get_orders_bucket, get

region = get_aws_region()  # From .env or config.json
bucket = get_orders_bucket()
custom_value = get("path.to.config.key")
```

**Using config in shell scripts:**
Configuration is read from `config.json` using `jq`.

## Infrastructure

### Create Infrastructure

From the project root, run:

```bash
./scripts/create_infra.sh
```

This creates the S3 bucket for orders data, uploads the orders data file, deploys the orders module (Lambda + API Gateway) with Terraform, and runs the smoke tests (`scripts/smoke_test_orders.sh`, which can also be run on its own against any base URL). It then creates the RAG v0 managed Bedrock knowledge base (`infra/modules/rag_v0/create_kb_infra.sh`, which needs a recent AWS CLI v2), saves its ID to `config.json` as `rag_v0.kb_id`, and runs the knowledge base smoke test (`scripts/smoke_test_kb_v0.py`). Configuration is read from `config.json`.

### Destroy Infrastructure

To remove all created resources:

```bash
./scripts/destroy_infra.sh
```

This destroys the RAG v0 knowledge base (with its IAM role and S3 bucket) and the orders module, and removes the orders S3 bucket and all its contents (requires confirmation).

### RAG v0 knowledge base

The RAG v0 knowledge base is a managed Amazon Bedrock Knowledge Base built with AWS CLI scripts, not Terraform. The scripts in `infra/modules/rag_v0/` are the source of truth for it. They run as part of `create_infra.sh` and `destroy_infra.sh`, and you can also run each step on its own from the project root:

```bash
# 1. Create the S3 bucket, upload data/knowledge-base/*.md, create the role, KB and data source, and run ingestion
./infra/modules/rag_v0/create_kb_infra.sh

# 2. Smoke test: KB status, ingestion status, and the 18-question retrieval eval (exit 0 = pass)
uv run python scripts/smoke_test_kb_v0.py

# 3. Destroy the KB, its IAM role and its S3 bucket (asks for confirmation)
./infra/modules/rag_v0/destroy_kb_infra.sh
```

The create script saves the bucket name, KB ID and data source ID to the `rag_v0` section of `config.json`. Re-running it reuses those values. The destroy script clears them. The create script needs AWS CLI v2 with the `bedrock-agent` commands.

See [infra/created_resources.md](infra/created_resources.md) for a list of resources.

## Tests

Tests live in `tests/` and run with pytest. The settings for pytest are in `pyproject.toml`. The agents code needs its workspace packages, so sync them first:

```bash
uv sync --all-packages

uv run pytest                    # all tests; live tests call Bedrock and need AWS credentials
uv run pytest -m "not live"      # routing logic only, no AWS calls
```

Tests that call an AWS service are marked `@pytest.mark.live`. The agents read their settings from `services/agents/config.json`, which holds the router model and the graph limits.

Type check and lint the agents code:

```bash
uv run pyright --pythonpath "$(uv run which python)" services/agents
uv run ruff check services/agents tests
```

## RAG regression check

The product questions node is checked against a frozen golden set. The baseline is the score of a known-good system, and a later run fails if any metric's mean drops by more than `max_drop` (0.05) from the baseline. Settings are in `evals/rag/product_eval_config.json`.

```bash
# Once, or when the knowledge base changes: generate the golden set (30 questions)
uv run --all-packages --group notebook python evals/rag/build_golden_set.py

# Once, on a known-good system: record the baseline
uv run --all-packages --group notebook python evals/rag/run_product_eval.py --save-baseline

# After each change to the RAG system or the product node: compare with the baseline
uv run --all-packages --group notebook python evals/rag/run_product_eval.py
```

The check exits with 1 when a metric regresses, and 2 when the golden set or baseline is missing. Each run writes its scores to `evals/results/rag/`. The offline unit tests for the pass/fail rule are in `tests/test_rag_regression.py`.

Regenerating the golden set changes the questions, so re-record the baseline after you do.

## Known issues

### A message with a product question and a refund request fails in the refunds branch

**Status:** open. Found on 2026-11-27 by running [notebooks/04_agents_walkthrough.ipynb](notebooks/04_agents_walkthrough.ipynb) (section 7).

**What happens:** a message that asks a product question and also asks about an order or a refund, for example *"Does the Weekly Repair Mask work on fine hair? And where is my order AC-1002?"*, gets the product answer and then the refunds fallback: *"I couldn't check your order right now..."*. The order lookup would have worked.

**Cause:** the graph runs the branches one after the other, in the order the intents appear. The product branch adds its answer to the message history first, so the history the refunds branch sends to Claude ends with an assistant message. Claude Sonnet 4.6 on Amazon Bedrock rejects that:

```
ValidationException: This model does not support assistant message prefill.
The conversation must end with a user message.
```

The refunds node catches the error and returns `REFUNDS_FALLBACK_REPLY`. The product branch would fail the same way if it ran after another branch.

**What works:** a message with only a product question, only an order or refund question, or only a general message.

**Affected code:** `services/agents/agent.py`. `refunds` and `product_questions` both send the shared history, which ends with the previous branch's reply, to the model.

**Why the tests missed it:** the unit tests in `tests/` use fake models that accept any message order, so the rule above is never checked.

**Workaround:** ask the product question and the order or refund question in separate messages.

**Fix:** not decided. The options are to give each branch a history that ends with the user's message, or to add the branch replies to the history only after all branches have finished. Either choice changes what the refunds branch sees, so it needs a decision and a test that enforces the rule. See the open questions in [ADR: Agent graph architecture](docs/adr/agent_graph.md).

## Frontend

To run the static site: 

```bash
cd frontend
uv run python -m http.server 5500
```

In a web browser, go to `http://localhost:5500/`.

**Note:** This project is using the starter code from [AnyCompany Hair Care: build a LangGraph agent on Amazon Bedrock](https://github.com/sdahal1/anycompany-hair-care-langgraph-tutorial/tree/main).

## Notebooks

The notebooks in `notebooks/` explore design choices before they go into the services. They are not part of the deployed system.

| Notebook | Purpose |
| --- | --- |
| `01_rag_v1_exploration.ipynb` | Explore the knowledge base, compare chunking strategies, and compare keyword, semantic and hybrid retrieval, then replay the chosen setup in OpenSearch |
| `05_product_questions_ragas_eval.ipynb` | Generate a synthetic test set from the knowledge base with ragas, run the product questions node on it, and score the answers. Uses Amazon Bedrock (Nova Pro and Titan Text Embeddings V2) and needs AWS credentials. Run `uv sync --all-packages --group notebook` first |

**Setup**

1. Install the notebook dependencies (a separate `notebook` group in `pyproject.toml`):

   ```bash
   uv sync --group notebook
   ```

2. Start Jupyter Lab from the project root:

   ```bash
   uv run --group notebook jupyter lab notebooks/
   ```

   In VS Code, instead open the notebook and select the `.venv` interpreter as the kernel.

**Requirements by section**

- **Dataset, chunking and in-memory retrieval:** nothing extra. These sections run offline.
- **Semantic and hybrid retrieval:** AWS credentials with access to Amazon Bedrock (Titan Text Embeddings V2) in the region set in `config.json`. Embeddings are cached in `notebooks/.cache/`, which is git-ignored.
- **OpenSearch:** a running OpenSearch instance. For local development, start one with Docker. The notebook has the exact command in its OpenSearch section. To use an AWS domain instead, set `OPENSEARCH_TARGET=aws` and `OPENSEARCH_HOST=<domain endpoint>` before starting Jupyter. Destroy the domain when you're done measuring, because it has a running cost.

Run the cells in order from top to bottom. Some cells depend on values set earlier, such as `STRATEGY` and `ALPHA`.