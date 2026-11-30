# Custodian · Bank Accounts Payable AI Agent

Custodian reads supplier invoices, shows the evidence behind each field, and records one simulated payment after independent approval.

The console accepts PDFs and scans. The backend extracts their fields, checks them against vendor and purchase records, and sends eligible invoices to the approval queue. A payment reference links each posting to its approval, checks, and original document.

[Project guide](project_info.txt) · [Interview explanation](Interview_Project_Explanation.txt) · [Architecture and roadmap](plan.md)

![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB) ![Next.js](https://img.shields.io/badge/Next.js-16-171717) ![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED)

## Demo

![Custodian invoice detail showing extracted fields, masked beneficiary evidence, and an independent approval status](docs/images/phase3-invoice.png)

Phases 1–6 are implemented. Phase 6 adds Keycloak roles, SPIRE workload identity, Infisical secrets, Cedar authorization, scoped agent tools, and a live Dogwood approval-history gate. Phases 7 and 8 remain pending. Follow the [architecture and implementation plan](plan.md) for the full design.

## Features

- Upload PDF, PNG, or JPEG invoices and retrieve the original document.
- Extract invoice identifiers, dates, currency, and amounts from embedded PDF text or Tesseract OCR. Inspect the source page for each field.
- Mask beneficiary evidence and send only validated fields through Presidio and LiteLLM. Use OpenAI for extraction and Groq for summaries, or use Gemini for both stages.
- Route missing or ambiguous amounts to correction. Send complete eligible invoices to an independent approver.
- Match vendor and beneficiary details, purchase orders, service receipts, totals, and prior payments. Hold a rescan when its invoice number already has an active review or payment for the same vendor.
- Review or reject invoices. Trace one simulated ledger posting back to its approval, evidence, and audit events.
- Resume a saved approval after restarting the API. Graph retries and concurrent approvals return one payment reference.
- Enforce separate human roles with Keycloak and authenticate ledger calls using short-lived SPIRE JWT-SVIDs.
- Deny posting tools to extraction and summary nodes. Invalidate approvals after edits, recheck the freeze at commit, and audit policy denials.
- Fetch the Gemini key from Infisical with a read-only gateway identity before starting LiteLLM.

## Tech stack

| Area | Tools |
| --- | --- |
| Console and API | Next.js, React, Python, FastAPI, Pydantic |
| Storage and ledger | PostgreSQL, SQLAlchemy, MinIO, boto3 |
| Invoice extraction | pypdf, Poppler, Tesseract, Pillow |
| Hosted model integration | Presidio, LiteLLM, OpenAI GPT-4o mini and Groq GPT-OSS 20B, or Gemini 3.1 Flash-Lite |
| Workflow and governance | LangGraph, Keycloak, SPIRE, Infisical, Cedar, Dogwood |
| Local deployment and testing | Docker Compose, unittest, FastAPI TestClient |

Later phases cover Great Expectations, OpenMetadata, MLflow, DeepEval, Langfuse, Prometheus, and Grafana. Their planned roles and acceptance checks are in [plan.md](plan.md).

## Run locally

Install Git, Python 3.13, and Docker Desktop with the Linux engine. Use PowerShell from the repository directory. The first build compiles the pinned MinIO release and may take several minutes.

```powershell
git clone https://github.com/vedasai-17/AI-agent-with-advanced-AI-Governance.git
Set-Location AI-agent-with-advanced-AI-Governance
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m tooling.bootstrap
```

Bootstrap generates local credentials in the ignored `.env`. The clerk, approver, auditor, and operator passwords are the corresponding `DEMO_*` values.

For the current demo, start [Phase 6 governance](#run-phase-6-governance) after setup.

### Run Phase 6 governance

```powershell
.\.venv\Scripts\python -m tooling.phase6 --check
.\.venv\Scripts\python -m tooling.phase6
```

Open [the Phase 6 console](http://localhost:3106) or [API docs](http://localhost:8106/docs). Use the four `DEMO_*` passwords in `.env`; Keycloak authenticates these users. The launcher builds the services, enrolls the SPIRE node, and starts the ledger, restricted OCR, Dogwood, Keycloak, and Infisical. The first Dogwood build compiles Rust and can take several minutes. Existing project volumes are retained.

To enable Gemini, set `GEMINI_API_KEY` in the ignored `.env`, then run:

```powershell
.\.venv\Scripts\python -m tooling.phase6 --models
```

The launcher seeds the key into the local Infisical project once, authenticates a project-viewer machine identity, fetches the key, and passes it to LiteLLM at startup. Infisical is available locally on port 8186. Bootstrap administrator credentials and gateway machine credentials stay in ignored `.local/infisical.json`. To rotate the provider key after initial seeding, update it in Infisical and rerun the launcher. It does not overwrite an existing vault secret from `.env`.

Without `--models`, invoices use local extraction. Both modes retain independent approval for every eligible invoice. Run the live acceptance script on a fresh Phase 6 database before uploading its reserved `12-INV-7011.pdf` sample:

```powershell
.\.venv\Scripts\python -m tooling.verify_governance
```

The verifier records a payment and leaves the audit evidence available. It writes a sanitized [verification report](docs/phase6-verification.json). A second unused fixture can be selected with `--sample 22-INV-7021.pdf`; otherwise use a fresh sandbox rather than deleting existing evidence. The static ledger token remains a compatibility option for earlier phases; the governed ledger accepts SPIRE credentials only.

Phase 6 is a single-host learning deployment. Keycloak uses a local password grant and SPIRE uses Unix UID selectors. Node tool scopes constrain the fixed workflow in trusted application code; they do not isolate arbitrary Python code. Stronger workload attestation and browser authorization-code login belong to a production deployment design.

### Run Phase 3 with local extraction

```powershell
$env:API_PORT = "8103"
$env:CONSOLE_PORT = "3103"
docker compose -p custodian-phase3 -f compose.yaml -f compose.extraction.yaml --profile extraction up -d --build --wait
```

Open [the local console](http://127.0.0.1:3103). The [API reference](http://127.0.0.1:8103/docs) is available after startup. This profile runs PDF parsing and Tesseract locally.

### Run Phase 4 reconciliation

```powershell
$env:API_PORT = "8104"
$env:CONSOLE_PORT = "3104"
docker compose -p custodian-phase4 -f compose.yaml -f compose.reconciliation.yaml --profile reconciliation up -d --build --wait
```

Open [the Phase 4 console](http://127.0.0.1:3104). Upload the [clean invoice PDF](examples/demo/01-clean.pdf) and then [its rescan](examples/demo/04-duplicate.png). The original remains in the approval queue. The rescan shows `PENDING_DUPLICATE` and a reference to the first record. The source files have different hashes.

![Phase 4 held invoice with a high risk rating and a pending duplicate reason](docs/images/phase4-reconciliation.png)

Upload the [beneficiary-mismatch invoice](examples/demo/03-changed-beneficiary.pdf) to see the trusted vendor check hold it. Risk and routing come from the verified checks. A summary failure leaves those decisions available for review.

To use Gemini with Phase 4, save `GEMINI_API_KEY` and merge the reconciliation overlay last.

```powershell
docker compose -p custodian-phase4 -f compose.yaml -f compose.models.yaml -f compose.gemini.yaml -f compose.reconciliation.yaml --profile models --profile reconciliation up -d --build --wait
```

### Run Phase 5 persistent workflows

```powershell
$env:API_PORT = "8105"
$env:CONSOLE_PORT = "3105"
docker compose -p custodian-phase5 -f compose.yaml -f compose.orchestration.yaml --profile orchestration up -d --build --wait
```

Open [the Phase 5 console](http://127.0.0.1:3105). Upload a valid invoice and confirm the saved approval message in the detail view. Restart the API with the same Compose files and project name, then approve or reject the invoice. The graph resumes the saved review step. Each revision has its own workflow thread.

For Gemini, add `-f compose.models.yaml -f compose.gemini.yaml` before `-f compose.orchestration.yaml` and include `--profile models`. Keep the orchestration overlay last.

Run `python -m tooling.verify_orchestration` against the local Phase 5 stack to exercise two real API restarts, simultaneous approval requests, one posting, and a rejection without payment.

![Phase 5 invoice awaiting a saved independent approval](docs/images/phase5-workflow.png)

### Configure OpenAI and Groq

Set `OPENAI_API_KEY` and `GROQ_API_KEY` in `.env`. To change models, use a LiteLLM OpenAI model name such as `openai/gpt-4o-mini` in `OPENAI_MODEL` and a Groq model ID such as `openai/gpt-oss-20b` in `GROQ_MODEL`. LiteLLM uses Groq's OpenAI-compatible API for review summaries. [OpenAI model reference](https://developers.openai.com/api/docs/models/gpt-4o-mini) · [Groq API reference](https://console.groq.com/docs/api-reference)

```powershell
$env:API_PORT = "8103"
$env:CONSOLE_PORT = "3103"
docker compose -p custodian-phase3 -f compose.yaml -f compose.models.yaml --profile models up -d --build --wait
docker compose -p custodian-phase3 -f compose.yaml -f compose.models.yaml --profile models exec api python -m tooling.model_smoke
```

The hosted smoke test makes a request to each configured provider using synthetic input.

### Use one Gemini key

Save your key as `GEMINI_API_KEY` in the local `.env`. The Gemini overlay runs both extraction and review summaries through LiteLLM. It defaults to Gemini 3.1 Flash-Lite. To change it, set `GEMINI_MODEL` to a Gemini API model ID. [LiteLLM Gemini integration](https://docs.litellm.ai/docs/providers/gemini)

```powershell
$env:API_PORT = "8103"
$env:CONSOLE_PORT = "3103"
docker compose -p custodian-phase3 -f compose.yaml -f compose.models.yaml -f compose.gemini.yaml --profile models up -d --build --wait
docker compose -p custodian-phase3 -f compose.yaml -f compose.models.yaml -f compose.gemini.yaml --profile models exec api python -m tooling.model_smoke
```

### Run the Phase 2 manual workflow

```powershell
$env:API_PORT = "8102"
$env:CONSOLE_PORT = "3102"
docker compose -p custodian-phase2 up -d --build --wait
```

Open [the manual console](http://127.0.0.1:3102). Phase 2 uses separate volumes. Enter the eight fields from the original, then choose **Submit for approval**. The clean sample uses vendor `V-101`, invoice `INV-1000`, date `2026-04-15`, order `PO-1000`, currency `INR`, total and line sum `18400.00`, and fictional beneficiary `990011220011`.

## Usage

1. Sign in as `clerk` and upload [the clean sample invoice](examples/demo/01-clean.pdf). In Phase 3 the extracted INR 18,400 total and source page appear in the detail view. The invoice enters **Awaiting approval**.
2. Upload [the unreadable scan](examples/demo/05-unreadable.png) to see a missing total routed for correction.
3. Sign in as `approver` and approve the clean invoice in **Review queue**. Look for its `PAY-…` reference under **Ledger**.
4. Sign in as `auditor` and look up that reference in **Audit trail**. The run shows the original receipt, extraction or manual entry, review decision, and posting.

Stop the project with the same Compose files, project name, and profile flags used to start it. Replace `up -d --build --wait` with `stop` to preserve the local volumes.

### API reference

The Phase 4 FastAPI documentation is available at [localhost port 8104](http://127.0.0.1:8104/docs).

| Endpoint | What it accepts or returns |
| --- | --- |
| `POST /session` | Username and password. Sets the local session cookie. |
| `POST /invoices` | One PDF, PNG, or JPEG as a multipart `file` up to 8 MiB. Returns the invoice ID, evidence, and current status. |
| `PATCH /invoices/{id}` | The current revision and corrected fields. |
| `POST /invoices/{id}/review` | The current revision and an `approve` boolean. |
| `GET /audit?reference=PAY-…` | The invoice, checks, approval, and posting history for that payment reference. |

Authenticated writes use the session cookie and the `X-Custodian-Request: console` header. The console supplies both.

## Results and verification

![Critical field accuracy improved from 25 of 36 with PDF text alone to 36 of 36 with PDF text plus Tesseract](docs/images/phase3-benchmark.png)

The OCR benchmark used 40 held-out synthetic documents, including 15 scans and four with unreadable totals. All four unreadable totals were left blank. Exact field accuracy uses the 36 legible documents as its denominator.

| Critical field | Embedded PDF text only | Embedded text plus Tesseract |
| --- | ---: | ---: |
| Vendor ID | 25/36 (69.4%) | 36/36 (100%) |
| Invoice number | 25/36 (69.4%) | 36/36 (100%) |
| Currency | 25/36 (69.4%) | 36/36 (100%) |
| Total | 25/36 (69.4%) | 36/36 (100%) |

These measurements describe local extraction on the synthetic set. Hosted model quality requires a separate live test and credentials. The test suite covers unreadable totals, masked evidence, malformed model responses, provider retry, independent approval, and duplicate posting prevention. [Machine-readable results](evaluation/phase3.json)

Phase 4 matched the expected route, risk band, and reason code for all 40 held-out invoices. It sent 12 to independent approval, held 24, and sent 4 for correction. None posted automatically. [Reconciliation benchmark](evaluation/phase4.json)

The Phase 5 regression run passed 36 tests across document intake, reconciliation, gateway contracts, and persistent approvals. The local PostgreSQL acceptance check resumed approvals across two API process restarts, returned one payment for concurrent approvals, and completed a rejection with no posting. The replay test also covers a lost response after the ledger committed.

The Phase 6 regression run passed 54 tests, including signed-token rejection, tool denial, and fail-closed temporal-policy checks. Live Docker checks cover all four Keycloak roles, denied self-approval, a denied ledger caller, a fresh SPIRE-authenticated posting, a stale approval after editing, a freeze, OCR isolation, database privilege separation, and read-only Infisical access. Real Gemini extraction and summary calls also passed through the vault-configured LiteLLM gateway. See [the recorded live checks](docs/phase6-verification.json).

Run the Phase 2–6 acceptance checks locally. Scan tests need Tesseract and Poppler on PATH. On Windows, `tesserocr` with English `eng.traineddata` in `.local` also supports scan tests.

```powershell
.\.venv\Scripts\python -m unittest tests.test_phase2 tests.test_phase3 tests.test_phase4 tests.test_phase5 tests.test_phase6 tests.test_gateways -v
.\.venv\Scripts\python -m tooling.evaluate_extraction
.\.venv\Scripts\python -m tooling.evaluate_reconciliation
```

## Dataset and models

The [demo fixtures](examples/demo/) and [held-out fixtures](examples/heldout/) were generated for this project from fictional vendors, orders, receipts, and payments. The held-out set varies document layouts, scan format and quality, and reference scenarios. Expected values are in the manifests. Embedded text and OCR text are normalized to typed fields with page evidence before outbound projection. Run `python -m tooling.fixtures` for demo data or `python -m tooling.fixtures --heldout` for the benchmark set.

The hosted extractor receives only validated field values and page numbers. The reviewer summary receives outcome codes. The backend retains the original, private beneficiary data, and the authority to route and post.

## Project structure

```text
ap/         FastAPI, document intake, policies, persistence and ledger
console/    Next.js console
docs/       Demo screenshot and benchmark chart
evaluation/ Reproducible synthetic benchmark reports
examples/   Synthetic invoices, labeled manifests and reference records
infra/      Profiles, dashboards and service configuration
policy/     Cedar rules and Dogwood history example
prompts/    Extraction and reviewer summary prompts
tests/      Workflow and gateway contract tests
tooling/    Bootstrap, fixture generators, smoke checks and evaluation
plan.md     Architecture, interfaces, governance and phase acceptance
project_info.txt  Technologies, file map, configuration and execution flows
Interview_Project_Explanation.txt  Spoken walkthrough and interview questions
```

## Future work

- Phase 7, pending permission, adds data lineage, reference-batch quality gates, and prompt promotion.
- Phase 8 adds the full operations and observability demonstration.
- Broaden the benchmark to cover more supplier layouts, OCR quality levels, taxes, and invoice totals.

## Contributing

Use a feature branch, run the tests for the phase you changed, and include synthetic examples in your pull request. Keep provider keys and real financial documents in your local environment.

## License and contact

Licensing is pending a maintainer decision. [Vedasai on GitHub](https://github.com/vedasai-17) · [Project issues](https://github.com/vedasai-17/AI-agent-with-advanced-AI-Governance/issues)
