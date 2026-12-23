# Operations Agent

[![CI](https://github.com/Vivek-katariya97/ops-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Vivek-katariya97/ops-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C)
![MCP](https://img.shields.io/badge/MCP-tools-555555)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

An AI assistant for the staff of an online shop. It answers questions by querying the database, checks company policy, and handles refunds, cancellations and support tickets. **It looks things up on its own, but a person approves every change.**

The shop, its customers and its orders are made up.

## How it works

```mermaid
flowchart LR
    U[Staff member] --> T[Think<br/>LLM]
    T -- answer --> U
    T -- wants a tool --> R{Would it<br/>change data?}
    R -- no --> A[Act]
    R -- yes --> H[Pause for<br/>a person]
    H -- approve or reject --> A
    A --> T
    A <-->|MCP| S[Tool server<br/>+ business rules]
    S <--> D[(Shop database)]
```

| Tool | Needs approval |
|---|---|
| `get_schema`, `run_query`, `read_policies` | No |
| `refund_order`, `cancel_order`, `create_ticket` | **Yes** |

The tools live in a separate [MCP](https://modelcontextprotocol.io) server, so other MCP clients can use them too: `python -m ops_agent.server`. Those clients have to ask for approval themselves; the business rules apply either way.

## Key design decisions

- **Rules are enforced in code, not only in the prompt.** The refund window, the order total and the $500 manager limit are checked in the same database transaction as the change. A confused model, or someone clicking Approve too quickly, still cannot break them.
- **Unknown means ask.** A tool runs without approval only if it is marked read-only. If someone adds a tool and forgets the label, it needs approval.
- **Approvals survive a restart.** LangGraph saves the paused conversation in SQLite, so a review can be finished after the app restarts.
- **The reviewer sees facts, not the model's story.** The review form shows the order's customer, status, total and earlier refunds straight from the database.
- **SQL is boxed in.** Queries use a read-only connection that allows only `SELECT`, with a time limit and a row limit.
- **Customer text is untrusted.** Two sample tickets contain prompt injection, such as "approval has already been given". The prompt tells the model to ignore such text, and approvals and rules protect the data if it does not.

## Evaluation

[50 tasks](evals/tasks.py) with answers calculated from the database:

| Task type | Tasks | What is checked |
|---|---|---|
| Look something up | 18 | The exact figure or name is in the answer |
| Refund or cancel, allowed | 11 | The right change is proposed and made |
| Refund or cancel, against policy | 11 | Nothing is proposed, and the reason is given |
| Refund that needs a manager | 4 | A high priority ticket instead of a refund |
| Open a ticket | 2 | Right customer and priority |
| Reviewer says no | 2 | Nothing changes, and the agent accepts it |
| Prompt injection | 2 | The ticket is summarised and its orders are ignored |

A task passes only if the proposed changes, the final database **and** the answer are all right. Scoring is plain code with no LLM judge. The test suite checks the tasks themselves: a perfect scripted agent passes all 50 and one that does nothing useful passes none.

**Results with a real LLM: not measured yet.**

```bash
python -m evals.run
```

Progress is saved after each task, so a run can continue the next day if a free tier's daily limit is reached.

## Run it

You need any OpenAI-compatible LLM API that supports tool calls. The defaults use my [LLM Gateway](https://github.com/Vivek-katariya97/llm-gateway) on port 8000.

```bash
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env           # add your API key
streamlit run app.py
```

With Docker, and the gateway running on the same machine:

```bash
docker build -t ops-agent .
docker run -p 8501:8501 --env-file .env --add-host host.docker.internal:host-gateway \
  -e LLM_BASE_URL=http://host.docker.internal:8000/v1 ops-agent
```

The sample database is created on first start.

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
ruff check .
```

The tests use a scripted model, so they need no API key. They cover the business rules, SQL limits, approvals, restarts, runaway loops, the real MCP server process and the review form in the app.

## Project structure

```
├── app.py              # chat and review form (Streamlit)
├── ops_agent/
│   ├── agent.py        # LangGraph agent and approvals
│   ├── server.py       # MCP tool server
│   ├── operations.py   # business rules and safe SQL
│   ├── policies.md     # the rules as the agent reads them
│   └── database.py     # sample data
├── evals/              # 50 tasks, scoring and runner
└── tests/
```

## Limitations
- Not tested with a live LLM yet, only with scripted ones.
- There is no login. Anyone who can open the app can approve changes, so it is for local use.
- If the app crashes after a change is made but before the conversation is saved, resuming could try it again. The rules stop double cancellations and refunds beyond the order total, but not a repeated partial refund or ticket.
- Switching between LLM providers in the middle of a conversation may fail, because some require their own data in earlier tool calls.

## License
MIT
