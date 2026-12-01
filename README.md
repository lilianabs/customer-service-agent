# customer-service-agent

A customer service assistant for AnyCompany Hair Care, built with LangGraph on AWS. It classifies what the customer wants, answers product questions from a knowledge base (RAG), handles order and refund requests, and hands eligible refunds to a human. It has four parts: the agents, the product information knowledge base, the orders service and a local web chat UI. They talk through an MCP server on Amazon Bedrock AgentCore Runtime.

The design is in [docs/architecture.md](docs/architecture.md), and the day-by-day plan is in [docs/implementation_plan.md](docs/implementation_plan.md).

## Contents

- [Project status](#project-status)
- [Configuration](#configuration)
- [Infrastructure](#infrastructure)
  - [Create Infrastructure](#create-infrastructure)
  - [Destroy Infrastructure](#destroy-infrastructure)
  - [RAG v0 knowledge base](#rag-v0-knowledge-base)
- [MCP server](#mcp-server)
- [Agents](#agents)
- [Tests](#tests)
- [RAG regression check](#rag-regression-check)
- [Technical notes](#technical-notes)
- [Known issues](#known-issues)
  - [A message with a product question and a refund request fails in the refunds branch](#a-message-with-a-product-question-and-a-refund-request-fails-in-the-refunds-branch)
  - [Eval limitations](#eval-limitations)
- [Pending work](#pending-work)
- [Frontend](#frontend)
- [Notebooks](#notebooks)

## Project status

As of 2026-12-01. Days 1 to 5 of the implementation plan are mostly done, and day 6 has started.

| Component | Status | Runs on |
| --- | --- | --- |
| Orders service | Deployed | AWS Lambda and API Gateway, data in S3 |
| Product information KB v0 | Deployed | Managed Amazon Bedrock Knowledge Base, created by AWS CLI scripts |
| MCP server | Deployed | Amazon Bedrock AgentCore Runtime |
| Agent graph (router, product questions, refunds, general) | Built and tested locally; not deployed | Local process; the AgentCore entrypoint is written but not deployed |
| Product questions evals | Golden set (30 questions), baseline and regression check done | Local scripts in `evals/rag/`, calling Bedrock |
| Refunds and agent-level evals | Not started | |
| Web chat UI | Static page, not connected to the agents | Local |

What's left is in [Pending work](#pending-work).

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

The agents have their own settings in `services/agents/config.json` (see [Agents](#agents)), and the regression check has its own in `evals/rag/product_eval_config.json`.

## Infrastructure

### Create Infrastructure

From the project root, run:

```bash
./scripts/create_infra.sh
```

This creates the S3 bucket for orders data, uploads the orders data file, deploys the orders module (Lambda + API Gateway) with Terraform, and runs the smoke tests (`scripts/smoke_test_orders.sh`, which can also be run on its own against any base URL). It then creates the RAG v0 managed Bedrock knowledge base (`infra/modules/rag_v0/create_kb_infra.sh`, which needs a recent AWS CLI v2), saves its ID to `config.json` as `rag_v0.kb_id`, and runs the knowledge base smoke test (`scripts/smoke_test_kb_v0.py`). Last, it deploys the MCP server to AgentCore Runtime and runs `scripts/smoke_test_mcp.sh` (see [MCP server](#mcp-server)). Configuration is read from `config.json`.

### Destroy Infrastructure

To remove all created resources:

```bash
./scripts/destroy_infra.sh
```

This destroys the MCP server first, then the RAG v0 knowledge base (with its IAM role and S3 bucket) and the orders module, and removes the orders S3 bucket and all its contents (requires confirmation).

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

## MCP server

`services/mcp-server/server.py` exposes the knowledge base and the orders service as MCP tools. It runs on Amazon Bedrock AgentCore Runtime, and the agents call it with SigV4-signed requests. Design decisions are in [ADR: MCP server](docs/adr/mcp_server.md).

| Tool | Group | Used by |
| --- | --- | --- |
| `search_product_information` | Product information | Product questions node, through `rag_client` |
| `get_order`, `return_policy`, `refund_status`, `refund_amount` | Orders (read-only) | Refunds node, through `orders_client` |
| `apply_refund` | Orders (writes) | Nobody: `orders_client` has no method for it, so the agents can't issue refunds |
| `get_product_inventory` | Orders | Nobody yet |

`scripts/create_infra.sh` deploys it and saves its ARN to `services/agents/config.json` (`mcp.runtime_arn`). To check it on its own, run `scripts/smoke_test_mcp.sh`.

## Agents

The agent graph is in `services/agents/agent.py`. It runs locally for now; the AgentCore entrypoint is written but not deployed. Design decisions are in [ADR: Agent graph](docs/adr/agent_graph.md).

```
START -> classify_intent -> next_step -> product_questions | refunds | general | END
refunds -> escalation (eligible refund request) | next_step
every other branch node, and escalation -> next_step
```

| Node | Model (`services/agents/config.json`) | What it does |
| --- | --- | --- |
| `classify_intent` | Amazon Nova Micro (`amazon.nova-micro-v1:0`) | Labels the latest message `product`, `refund` and/or `other`, with structured output. Sees the last `router_history_messages` messages, so follow-ups like "It's AC-1001" are classified correctly |
| `product_questions` | Claude Sonnet 4.6 (`us.anthropic.claude-sonnet-4-6`) | v0 RAG: searches the KB (`product_top_k` passages), answers only from the passages, and appends the source file names |
| `refunds` | Claude Sonnet 4.6 | Tool loop with the read-only orders tools plus `escalate_to_human`, at most `refunds_max_tool_rounds` rounds. Answers order status questions, and checks refund eligibility under the 30-day policy |
| `escalation` | None | Logs the refund case as one structured `refund_escalation` line. A ticket or queue plugs in here later |
| `general` | Amazon Nova Micro | Short reply to greetings and off-topic messages. Never states company facts. A fixed reply is the fallback |

How it works:

- **State:** `messages` (appended), `pending_intents`, `product_sources` and `escalation`. Each node returns only the keys it changes.
- **Several intents in one message:** the branches run one after another, in the order the intents appear. See the [known issue](#a-message-with-a-product-question-and-a-refund-request-fails-in-the-refunds-branch) with this.
- **Refund safety:** the agent can't issue refunds. `escalate_to_human` checks eligibility again in code, so an ineligible order can't be escalated even if the model asks. The case sent to a human has no customer name or email, and `get_order` removes them before the model sees the order.
- **Memory:** an in-memory checkpointer keyed by `thread_id`, so a conversation keeps its history within one process. Tool calls stay inside the refunds node and don't enter the history.
- **Clients:** `rag_client.py` and `orders_client.py` call the MCP server through `mcp_client.py`. The tests replace them with fakes (`tests/conftest.py`).
- **Configuration:** `services/agents/config.json`. The `AWS_REGION`, `MCP_RUNTIME_ARN` and `MCP_URL` environment variables override it.
- **Tracing:** LangSmith, set up in `services/agents/.env` (copy `.env.example`). Tracing is off unless `LANGSMITH_TRACING=true`.

Run it locally. It serves `POST /invocations` on port 8080, like AgentCore Runtime:

```bash
uv run python services/agents/agent.py
curl -X POST localhost:8080/invocations -H 'Content-Type: application/json' \
     -d '{"prompt": "I want a refund for order AC-1001"}'
```

To step through every node yourself, use `notebooks/04_agents_walkthrough.ipynb`.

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

The check exits with 1 when a metric regresses, and 2 when the golden set or baseline is missing. Each run writes its scores to `evals/results/rag/`. The offline unit tests for the pass/fail rule are in `tests/test_rag_regression.py`. A full run takes about 7 minutes.

Regenerating the golden set changes the questions, so re-record the baseline after you do.

### Baseline

Recorded on 2026-11-30 against KB v0, on the 30 questions in `data/eval/product_questions_golden.csv`. A second run the same day passed, with every metric within 0.012 of the baseline.

| Metric | What it checks | Baseline |
| --- | --- | --- |
| Faithfulness | The answer's claims are supported by the passages the node retrieved | 0.957 |
| Answer relevancy | The answer addresses the question | 0.738 |
| Context recall | The retrieved passages contain what the reference answer needs | 0.978 |
| Factual correctness | The answer matches the reference answer | 0.669 |

Faithfulness compares the answer with the retrieved passages, and factual correctness compares it with the reference answer. High faithfulness and lower factual correctness means the answers stick to their passages but don't always match the references, which haven't been reviewed yet.

### How it works

| File | Purpose |
| --- | --- |
| `evals/rag/build_golden_set.py` | Builds a ragas knowledge graph from `data/knowledge-base/`, generates the questions and reference answers, and saves them |
| `evals/rag/run_product_eval.py` | Runs the product questions node on each golden question, scores the answers and compares them with the baseline |
| `evals/rag/ragas_common.py` | Shared code: Bedrock judge models, the knowledge base loader, the node runner and scoring |
| `evals/rag/regression.py` | The pass/fail rule, with no AWS imports so it can be unit tested |

Technical details:

- **Judge models:** Amazon Nova Pro (`us.amazon.nova-pro-v1:0`) generates the questions and judges the answers, and Amazon Titan Text Embeddings V2 (`amazon.titan-embed-text-v2:0`) embeds them. Nova Pro is a different model family from Claude, which answers the questions, so the judge doesn't grade its own answers. The first version used OpenAI and was moved to Bedrock when the OpenAI credits ran out.
- **Bedrock finish reason:** ragas only accepts OpenAI-style finish reasons (`stop`), so it treated every complete Bedrock answer (`end_turn`) as cut off. `BedrockLLMWrapper` in `ragas_common.py` checks the `normalized_finish_reason` that `langchain_aws` adds instead.
- **Knowledge graph:** headlines, headline splitting, keyphrases, document summaries, summary embeddings and cosine similarity links. The similarity threshold is 0.3, not ragas' default of 0.5. The documents are short and most pairs score below 0.5, so at 0.5 the generator found no clusters.
- **Question types:** single-hop questions only, built from keyphrases. The multi-hop synthesizers need entities that this graph doesn't have, so they produced nothing.
- **Metrics:** ragas' older metric classes through `evaluate()`, because the newer `ragas.metrics.collections` classes can't use a Bedrock model directly. Ragas names some result columns with their settings, such as `factual_correctness(mode=f1)`, so the code matches columns by prefix.
- **Rate limits:** ragas runs with 2 workers, 10 retries and up to 60 s between retries (`product_eval_config.json`).
- **Dependencies:** `ragas`, `rapidfuzz` (needed by test set generation) and `langchain-community` are in the `notebook` dependency group.

## Technical notes

Problems found while building and testing, and how they were solved:

- **MCP calls in Jupyter:** `mcp_client.McpClient.call_tool` uses `asyncio.run()`, which fails inside Jupyter's event loop. The notebooks run MCP calls in one worker thread. Notebook 05 adds a 90-second timeout, so a stalled call fails instead of blocking the cell. Scripts and the AgentCore server don't need this.
- **"Session termination failed: 404":** the MCP client asks the server to end its session after each call, and AgentCore Runtime doesn't support that request. It's harmless, and the notebooks and eval scripts silence it.
- **AgentCore cold start:** the first MCP call after the server has been idle took about 40 s. Later calls take about 5 s.
- **Notebook kernel:** select the project's `.venv` kernel (`customer-service-assistant (3.13.5)`), not Anaconda. A kernel that has been interrupted many times can hang on network calls; restart it.
- **Notebook outputs:** reload a notebook from disk after it has been changed outside the editor, or saving from the editor overwrites the change.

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

### Eval limitations

- **No multi-hop questions:** the golden set has single-hop questions only (see [How it works](#how-it-works)).
- **References not reviewed:** the reference answers were written by the generator and haven't been checked by a person, so factual correctness can be wrong where a reference is wrong.
- **Typos in questions:** some generated questions have typos ("frree shippng"). Ragas does this on purpose to vary the question style.
- **Deprecation warnings:** ragas' older metric classes and `LangchainEmbeddingsWrapper` print deprecation warnings, and `langchain-community` (used by notebook 05's document loader) is no longer maintained. Everything still works.
- **Emoji in answers:** the product node sometimes adds emoji. Its prompt doesn't forbid them, unlike the refunds prompt.

## Pending work

From the open items in the [implementation plan](docs/implementation_plan.md), in order.

**Agents (day 5)**

- [ ] Fix the [known bug](#a-message-with-a-product-question-and-a-refund-request-fails-in-the-refunds-branch) with messages that have several intents. Add a test with a fake model that rejects a conversation ending with an assistant message, like Bedrock does.
- [ ] Deploy the agents to AgentCore Runtime (the `agents` module).
- [ ] Short-term memory with the AgentCore Memory checkpointer, replacing the in-memory one, so conversations survive restarts. Long-term memory if time allows.
- [ ] Enable CloudWatch Transaction Search for the agent traces.

**Evals and guardrails (day 6)**

- [ ] Golden set and ragas evals for the refunds agent.
- [ ] Agent-level evals: intent router accuracy on labelled messages, and end-to-end conversation scenarios under `evals/system/`.
- [ ] Guardrails: add a max request length. The max tokens per model call and `recursion_limit` are already enforced from `services/agents/config.json`.
- [ ] Improve the product questions evals: multi-hop questions (add entity extraction to the graph), a review of the reference answers, and a move to ragas' newer metric classes.
- [ ] Update the architecture diagram in `docs/architecture.md`.

**System test and UI (day 7)**

- [ ] Connect the web chat UI to the deployed agents.
- [ ] Run scripted conversations and measure cost per conversation and p50 and p95 latency.

**Later phases (days 8 to 12)**

- [ ] The `Retriever` interface and the `RAG_VARIANT` setting, then KB variants v1 (OpenSearch) and v2 (S3 Vectors), and their comparison.
- [ ] Run the RAG regression check in CI.
- [ ] Agentic RAG for product questions, and its comparison with the current v0 workflow.

## Frontend

To run the static site: 

```bash
cd frontend
uv run python -m http.server 5500
```

In a web browser, go to `http://localhost:5500/`. It isn't connected to the agents yet.

**Note:** This project is using the starter code from [AnyCompany Hair Care: build a LangGraph agent on Amazon Bedrock](https://github.com/sdahal1/anycompany-hair-care-langgraph-tutorial/tree/main).

## Notebooks

The notebooks in `notebooks/` explore design choices before they go into the services. They are not part of the deployed system.

| Notebook | Purpose |
| --- | --- |
| `01_rag_v1_exploration.ipynb` | Explore the knowledge base, compare chunking strategies, and compare keyword, semantic and hybrid retrieval, then replay the chosen setup in OpenSearch |
| `02_rag_experiment_design.ipynb` | Choose the fixed RAG parameters for the v1 and v2 comparison, saved in `evals/rag/experiment_config.json` |
| `03_rag_v0_exploration.ipynb` | Build and measure the managed Bedrock Knowledge Base used as the v0 baseline |
| `04_agents_walkthrough.ipynb` | Run each agent node and the whole graph on a greeting, a product question and refund requests, step by step. Calls Bedrock and the deployed MCP server |
| `05_product_questions_ragas_eval.ipynb` | The ragas evaluation of the product questions node, cell by cell. `TESTSET_SIZE = 3` keeps a run to about 2 minutes. For regression runs, use the scripts in [RAG regression check](#rag-regression-check) |

**Setup**

1. Install the notebook dependencies (a separate `notebook` group in `pyproject.toml`). Notebooks 04 and 05 also need the agents' workspace packages:

   ```bash
   uv sync --all-packages --group notebook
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
- **Agents and evals (notebooks 04 and 05):** AWS credentials with Bedrock access (Claude Sonnet 4.6, Nova Micro, Nova Pro and Titan Text Embeddings V2), and the deployed knowledge base and MCP server.

Run the cells in order from top to bottom. Some cells depend on values set earlier, such as `STRATEGY` and `ALPHA`.
