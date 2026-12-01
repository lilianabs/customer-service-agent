# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Customer Service Agent**: A hair care product customer service chatbot built with LangGraph that runs on AWS. The system detects user intent, answers product questions via RAG, and handles refund requests with escalation to humans.

Key documents:
- [Architecture](docs/architecture.md) — system design, components, tech stack
- [Implementation Plan](docs/implementation_plan.md) — 7-day development timeline

## Development Setup

**Python version**: 3.13 (pinned in `.python-version`)

**Package management**: Uses `uv` instead of pip. Install dependencies and run commands via `uv`:

```bash
# Install all dependencies
uv sync

# Run a script or module
uv run python <script.py>

# Run the local frontend web server
cd frontend && uv run python -m http.server 5500
# Then open http://localhost:5500/ in a browser
```

### Running tests

Tests live in `tests/` and use pytest (configured in the root `pyproject.toml`). The agents code needs the workspace packages, so sync them first:

```bash
uv sync --all-packages             # installs the services/agents dependencies too

uv run pytest                      # all tests (live tests call Bedrock, need AWS credentials)
uv run pytest -m "not live"        # routing logic only, no AWS calls
uv run pytest tests/test_agent_router.py::test_normalize_intents   # one test
```

Tests marked `live` are tagged with `@pytest.mark.live`. Add that marker to any test that calls Bedrock or another AWS service, so `-m "not live"` stays free of AWS calls.

Type checks and lint for the agents code:

```bash
uv run pyright --pythonpath "$(uv run which python)" services/agents   # type check
uv run ruff check services/agents tests                                 # lint
```

## High-Level Architecture

The system has four main components:

### 1. **Agents** (`services/agents/`)
Three LangGraph agents deployed on AWS Bedrock AgentCore:
- **Intent Router**: Classifies user intent and hands off to the right agent
- **Product Questions**: Answers product questions using the RAG service, queries inventory via Orders service
- **Refunds**: Checks order eligibility against 30-day return policy, escalates to human if approved

All agents go through thin client wrappers (`rag_client`, `orders_client`) so logic is testable and RAG variants are swappable.

### 2. **RAG Service** (`services/rag/`)
Exposes one retrieval interface with two interchangeable backends, selected by `RAG_VARIANT` environment variable:

| Variant | Backend | Details |
|---------|---------|---------|
| `v1` | OpenSearch | Full control over chunking, embedding, ranking; higher operational cost |
| `v2` | Bedrock Knowledge Bases | Managed ingestion; limited control over retrieval |

Both variants implement the same `Retriever` interface and read source documents from `data/knowledge-base/`. The variant is selected at deployment time (Terraform sets it) and can be overridden per evaluation run.

### 3. **Orders Service** (`services/orders/`)
AWS Lambda + API Gateway serving order status and inventory from S3 static files. Provides endpoints:
- `get_order` — fetch order details by ID
- `return_policy` — check 30-day refund eligibility
- `refund_status`, `refund_amount`, `apply_refund` — manage returns

The mock data store in `services/orders/store.py` loads from JSON and resolves relative dates (`purchased_days_ago`) to keep the demo evergreen. Dates are always relative to today, so the 30-day window stays valid.

### 4. **Frontend** (`frontend/`)
Static HTML/CSS/JavaScript chat UI, runs locally. Not deployed. Connects to the agents via HTTP, reads agent endpoints from Terraform outputs.

## Infrastructure (Terraform)

Root in `infra/`, organized by module:

| Module | Provisions | Deployed on |
|--------|-----------|-------------|
| `orders` | Lambda, API Gateway, S3 bucket, IAM | AWS |
| `rag` (v1, v2) | OpenSearch or Bedrock Knowledge Base, S3, IAM | AWS |
| `agents` | Bedrock AgentCore runtime, IAM | AWS |
| `rag_v0` (AWS CLI scripts, not Terraform) | Managed Bedrock Knowledge Base, S3 bucket, IAM role | AWS |

- Remote state stored in S3
- `RAG_VARIANT` environment variable set by Terraform for the deployed RAG service
- Cost control: OpenSearch has a fixed running cost; destroy it when not measuring

Common patterns:
```bash
cd infra
terraform init
terraform plan -var-file="environments.tfvars"
terraform apply
terraform output  # Reads endpoints for frontend and eval scripts
terraform destroy # Removes all resources; use scripts/destroy_all to wrap
```

### RAG v0 knowledge base (AWS CLI scripts)
The v0 managed Bedrock KB is created by scripts in `infra/modules/rag_v0/`, not Terraform. From the project root:
```bash
./infra/modules/rag_v0/create_kb_infra.sh    # S3 bucket + upload, IAM role, managed KB, data source, ingestion
uv run python scripts/smoke_test_kb_v0.py    # KB status, ingestion status, 18-question retrieval eval; exit 0 = pass
./infra/modules/rag_v0/destroy_kb_infra.sh   # removes KB, IAM role and S3 bucket (asks for confirmation)
```
- `scripts/create_infra.sh` and `scripts/destroy_infra.sh` run these steps with the orders stack.
- The MCP server (`services/mcp-server/`, AgentCore Runtime) is deployed by `create_infra.sh` after the KB, and destroyed first by `destroy_infra.sh`. It runs `scripts/smoke_test_mcp.sh` at the end of create.
- State lives in the `rag_v0` section of `config.json` (`bucket_name`, `kb_id`, `data_source_id`). Create writes it, destroy clears it.
- Requires AWS CLI v2 with `bedrock-agent` commands.

## Key Development Patterns

### Testing RAG retrieval
The RAG service has an interface contract (planned for Day 8; `services/rag/core` does not exist yet). To test a variant:
```python
from services.rag.core import Retriever
# RAG_VARIANT env var selects v1 or v2 implementation
retriever = Retriever()
results = retriever.retrieve("question here")
# results is a list of (passage, source) tuples
```

### Testing agents locally
Agents are LangGraph graphs that invoke tool functions (built on Day 5; module names may change). To test:
```python
from services.agents.intent_router import graph as router_graph
from services.agents.product_qa import graph as qa_graph

state = {"messages": [{"role": "user", "content": "..."}]}
output = router_graph.invoke(state)
```

Mock the `orders_client` and `rag_client` for isolated tests.

### Guardrails
Cost limits are enforced:
- Max request length (characters)
- Max tokens per LLM call
- `recursion_limit` on agent graphs to prevent loops

Values are set per agent in `services/agents/` and enforced at invocation time.

## Data and Evaluation

### Knowledge Base
Source documents in `data/knowledge-base/`:
- Product specs, FAQs, usage guides
- Ingested by both RAG variants
- Updated as needed; ingest pipeline re-indexes automatically

### Golden Evaluation Set
Product questions: 30 questions with reference answers and reference passages in `data/eval/product_questions_golden.csv`, generated with ragas from the knowledge base by `evals/rag/build_golden_set.py` and frozen. The refunds and agent-level golden sets are not written yet.

### RAG regression check
`evals/rag/run_product_eval.py` scores the product questions node on the golden set and fails (exit 1) if any metric's mean drops more than `max_drop` (0.05) below the baseline in `evals/results/rag/baseline_product_questions.json`. Settings are in `evals/rag/product_eval_config.json`; the judge is Amazon Nova Pro on Bedrock. Commands and technical details are in the README's "RAG regression check" section.

### Evaluation Results
- RAG evaluation results (retrieval quality, answer quality, latency, cost): `evals/results/rag/`
- System evaluation results (cost per conversation, p50/p95 latency): `evals/results/system/`

## Development Workflow

1. **Update knowledge base** → re-ingest by both RAG variants and run RAGAS regression test
2. **Update agent logic** → test locally against mocked services, then deploy via Terraform
3. **Compare RAG variants** → run evals on the golden set, results saved under `evals/results/`
4. **Measure system** → run end-to-end conversations through both RAG variants, compute metrics

## Observability

- **Agent traces**: AgentCore sends to CloudWatch; enable Transaction Search to view them
- **LangSmith traces**: controlled by the `LANGSMITH_*` vars in `services/agents/.env` (copy from `services/agents/.env.example`); `agent.py` loads that file at startup
- **RAG latency**: Structured logs tagged with variant; custom CloudWatch metrics
- **Orders service**: Lambda and API Gateway logs

## Important Notes

- **Current status (as of Dec 1, 2026)**: Days 1–4 of the plan are done: repo and Terraform setup, orders service deployed, managed KB v0 deployed, and the MCP server for product information and orders. Day 5 so far: the agent graph in `services/agents/agent.py` (intent router, product questions v0, refunds agent with escalation, general node), with `rag_client`, `orders_client` and the shared `mcp_client`, tested locally. Day 6 so far: the product questions golden set (30 questions), its baseline and the ragas regression check in `evals/rag/`. Notebooks `04_agents_walkthrough.ipynb` (runs every node) and `05_product_questions_ragas_eval.ipynb` (the ragas eval, cell by cell) are in `notebooks/`. Known bug, not fixed: a message with a product question and a refund or order question fails in the refunds branch (see [README known issues](README.md#known-issues)). Not yet built: memory, AgentCore deployment of the agents and CloudWatch Transaction Search (rest of Day 5), refunds and agent-level evals plus the max request length guardrail (Day 6), system test and web chat UI connection (Day 7), and the RAG `Retriever` interface with v1 and v2 variants (Day 8 onward). The README's "Project status" and "Pending work" sections hold the full list.
- **Development is time-boxed**: 7-day plan in [implementation_plan.md](docs/implementation_plan.md) with clear exit checks and a cut line for scope if days slip.
- **One environment only**: No dev/prod split.
- **Model routing and the monitoring dashboard are out of scope** for this phase (see Roadmap in architecture.md).
- **AWS access required**: Bedrock quota, S3, Lambda, API Gateway, OpenSearch (optional for v1 measurements).

## References

- Starter code adapted from [AWS LangGraph tutorial](https://builder.aws.com/content/3HS7p4Dme6C7ZXTZTq0Edy2NzPB/what-is-langgraph-a-beginners-guide-to-ai-agents-on-amazon-bedrock)
- RAGAS for evaluation: https://github.com/explodinggradients/ragas
