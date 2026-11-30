# Custodian architecture and implementation plan

Custodian is a learning project for a bank's accounts payable team. It records the evidence behind a supplier invoice, obtains the required business authorization, and posts a simulated payment to a local ledger. The public course page and its architecture diagram informed the service choices. The workflows and code here use synthetic records and local payment entries. [Public project reference](https://www.krishnaik.in/project/sss)

## Delivery status

| Phase | Implementation and acceptance |
| --- | --- |
| 1. Map the invoice journey | Create a fictional vendor, purchase order, service receipt and five labeled demo invoices. Review the expected outcomes against the source records. |
| 2. Manual accounts payable | Run the Next.js console, FastAPI services, PostgreSQL and MinIO. A clerk uploads and types in the details. A separate approver authorizes a single simulated posting. Repeated approvals and retries keep the same payment reference. |
| 3. Document extraction and model gateway | Read text PDFs locally with pypdf. Use Tesseract on scans, retain masked page evidence, and route incomplete extraction for correction. LiteLLM connects to OpenAI for extraction and Groq for the reviewer summary, with Gemini available for both stages using one key. Validate the hosted output against local evidence and retain the independent approval step. |
| 4. Matching and risk assessment | Reconcile invoices against vendor records, purchase orders, service receipts, totals, pending copies and prior payments. Persist the risk band, specific reason codes and source references before asking a model for a review summary. Keep independent approval in force. |
| 5. Agent orchestration | LangGraph connects extraction, verification, summary, independent review and posting. PostgreSQL checkpoints preserve the paused review. The API resumes the same thread after an authorized decision, and ledger retries return one posting. |
| 6. Identity, policy and runtime governance | Enforce Keycloak human identity, SPIRE workload credentials, Infisical secrets, Cedar authorization and the revision-bound approval rule. Replay the temporal example with Dogwood. Verify restricted tools, denial paths and payment freeze. |
| 7. Data and model lifecycle | Validate reference batches with Great Expectations and publish catalog metadata and lineage to OpenMetadata. Register candidate prompts in MLflow and use DeepEval and exact checks to gate promotion. |
| 8. Operations and demonstration | Link ledger events, policy decisions, model traces and run IDs. Observe failures in Grafana and Langfuse. Reconstruct one posting from the ledger reference and demonstrate recovery while preserving exactly one posting. |

Phases 6–8 describe the target architecture. The repository contains scaffolding for those phases, and each phase needs its own approval and acceptance check before it becomes an active demo milestone.

## Business workflow

1. A clerk uploads a PDF, PNG or JPEG. The API generates an invoice ID and stores the original by its SHA-256 digest in MinIO. PostgreSQL records the uploader, timestamp, revision and audit event.
2. In Phase 2 the clerk enters the vendor ID, invoice number, date, currency, purchase order, total, line sum and beneficiary. In Phase 3 the restricted runner extracts embedded text or renders and OCRs the source page. The API stores typed fields, amounts in integer paise, line items and page references.
3. The hosted path projects only validated field snippets and page numbers. It keeps original files and beneficiary data local, passes the projection through Presidio, and calls OpenAI through LiteLLM. The backend checks the answer against independently parsed evidence. Missing, conflicting and malformed outputs require correction.
4. Existing approval checks compare the invoice with seeded reference data. Groq receives only outcome codes and pass or fail values and returns a reviewer summary. That sentence is display text. The backend alone determines the queue and payment state.
5. An authorized approver other than the uploader or latest editor reviews the evidence. Approval binds to the invoice revision. In Phase 3 a clean invoice still enters this queue after extraction.
6. The ledger checks the current revision, authorization, freeze state, and payment uniqueness in a database transaction. It uses the beneficiary from the approved vendor record. The posting and its audit event commit together. MinIO receives an archived copy of each event.
7. In the target design, the written policy may allow a verified low-risk invoice below the INR 25,000 demo threshold to post automatically. Changed beneficiary evidence, duplicate payments and integrity violations lead to a hold.

The demo includes an INR 18,400 clean invoice, a valid INR 28,400 invoice, a beneficiary mismatch, a rescan of the clean invoice and a scan with an unreadable total. The original labels reflect the target workflow. Phase 3 sends valid extractions to independent approval. [Demo fixtures and reference records](examples/demo/)

## System architecture

```mermaid
flowchart LR
    Clerk[Clerk · Approver · Auditor · Operator] --> Console[Next.js console]
    Console --> API[FastAPI accounts payable API]
    API --> Postgres[(PostgreSQL records and checkpoints)]
    API --> Objects[(MinIO originals and audit archive)]
    API --> OCR[Restricted PDF and Tesseract runner]
    OCR --> API
    API --> PII[Presidio analyzer and anonymizer]
    PII --> Gateway[LiteLLM gateway]
    Gateway --> OpenAI[OpenAI structured extraction]
    Gateway --> Groq[Groq reviewer summary]
    API --> Ledger[Internal payment ledger]
    Ledger --> Postgres
    Keycloak[Keycloak human identity] -. target .-> API
    SPIRE[SPIRE workload identity] -. target .-> Ledger
    Vault[Infisical secrets] -. target .-> Gateway
    Policy[Cedar policy and Dogwood temporal rules] -. target .-> API
    Policy -. target .-> Ledger
    Graph[LangGraph checkpoints and approval interrupts] -. target .-> API
    Loader[Seed loader and Great Expectations] -. target .-> Postgres
    Postgres -. catalog and lineage .-> Catalog[OpenMetadata · PostgreSQL · Elasticsearch]
    Registry[MLflow and DeepEval] -. prompt promotion .-> API
    API -. redacted traces .-> Trace[Langfuse · ClickHouse · Redis]
    API -. operational metrics .-> Metrics[Prometheus and Grafana]
```

The base Compose profile runs the console, API, database migration, ledger, PostgreSQL and MinIO. The extraction profile adds the isolated OCR runner. The hosted profile adds the two Presidio containers and LiteLLM. Browser traffic goes through the console proxy. The ledger, OCR service, database and object store remain on Docker networks. The OCR service uses its own internal network, a read-only filesystem and resource limits. Provider calls leave the local stack through the configured gateway.

## Boundaries and tools

| Component | Tooling | Input and output |
| --- | --- | --- |
| Console and public API | Node.js, Next.js, React, Python, FastAPI, Pydantic | Upload and original download. Evidence, review queue, ledger and audit lookup. |
| Business storage | PostgreSQL, SQLAlchemy, psycopg | Invoice revisions, vendor master, purchase orders, receipts, payment history, approvals, postings and audit events. Monetary values use paise. |
| Original and archive storage | MinIO, boto3 | Content-addressed originals and archived JSON events. Object retention protects the audit copies. |
| OCR and data projection | pypdf, Poppler, Tesseract, Pillow, Presidio | Parse embedded text first. OCR scanned pages and images. Ship only validated snippets to hosted extraction. |
| Model gateway | LiteLLM, OpenAI GPT-4o mini, Groq-hosted GPT-OSS 20B, Gemini 3.1 Flash-Lite | JSON field extraction and a short summary from approved finding codes. The optional Gemini overlay uses one Gemini key for both calls. |
| Agent and authorization | LangGraph, Cedar, Dogwood | Target graph checkpoints and review interrupts, service authorization and temporal approval rules. |
| Identity and secrets | Keycloak, SPIRE, Infisical, Redis | Human roles, short-lived workload identity and central provider secrets. |
| Metadata and data quality | OpenMetadata, PostgreSQL, Elasticsearch, Great Expectations | Catalog, ownership, sensitivity tags, ledger lineage and reference batch validation. |
| Model lifecycle | MLflow, DeepEval | Prompt registry, candidate validation, held-out comparison and approved alias promotion. |
| Observability | Langfuse, ClickHouse, Redis, Prometheus, Grafana | Trace IDs, model and prompt versions, summary diagnostics, metrics and alerts. |

### Request and data interfaces

| Interface | Contract |
| --- | --- |
| `POST /invoices` | Multipart file. Returns the run ID, metadata, extraction evidence and initial review state. |
| `PATCH /invoices/{id}` | Current revision and changed typed fields. Saves the revision, records who edited it and clears any previous approval. |
| `POST /invoices/{id}/review` | Current revision and approve or reject. The ledger is invoked only for an approved, eligible invoice. |
| `GET /invoices/{id}/original` | Authenticated download of original bytes. |
| `GET /audit?reference=PAY-…` | Ledger reference resolves to document, checks, approval, posting and event history. |
| Internal OCR `POST /read` | File bytes in, bounded text pages out. |
| Internal ledger `POST /post` | Run ID, revision and authenticated workload. Applies posting rules inside the database transaction. |
| LiteLLM `/v1/chat/completions` | Aliases `ap-extract` and `ap-risk`. The former receives the projected evidence. The latter receives only finding codes, levels and boolean results. |

Duplicate protection uses a unique invoice posting plus the vendor and invoice-number key and a purchase-order reservation in the sandbox. The ledger serializes financial state changes with the freeze check. Returns and retries read the existing payment reference. A model outage leaves extraction recoverable. An unreadable total or a disagreement between model and evidence leaves the invoice unposted for correction.

### Phase 4 reconciliation rules

| Evidence | Risk band and outcome |
| --- | --- |
| Vendor, order, beneficiary, currency, amount, receipt, line sum or duplicate check fails | High risk and held. A specific failed check identifies the reference record where available. |
| Required field is absent or the document is ambiguous | Unassessed and sent to correction, provided no hold has already taken precedence. |
| References match and the total exceeds INR 25,000, or the evidence was revised | Medium risk and independent approval required. |
| All checks pass on the original invoice at or below INR 25,000 | Low risk and independent approval required. |

Phase 4 detects an active copy using the vendor and invoice number before any payment is made. The active copy check and queue transition share the database transaction. Historical and posted copies have distinct reason codes. A rejected original releases its claim and an operator can re-evaluate a blocked copy. The ledger repeats the checks against current reference data before posting.

The summary model receives only the approved set of check outcomes and reason codes. The workflow records its output separately from the reconciliation decision. A model summary failure creates an audit event and the recorded hold or review status remains in force.

### Phase 5 workflow persistence

The orchestration profile runs extraction, verification, the optional summary, independent review, and posting as LangGraph nodes. Verification uses the Phase 4 checks. A review interrupt saves a checkpoint under `invoice_id:revision`. The API records the authorized human decision in PostgreSQL and resumes that thread. Rejection ends the graph. Posting invokes the internal ledger endpoint.

The PostgreSQL saver creates its schema at API startup. Per-invoice advisory locks serialize graph invocations across processes. Financial writes continue to use the ledger transaction lock. Graph state contains the invoice ID, revision, and status. Invoice evidence and approvals stay in the business records. The detail response exposes the workflow thread, pending steps, and whether approval is waiting.

A crash before checkpointing a successful ledger call can replay that node. Ledger uniqueness and the existing posting lookup preserve the original payment reference. Revising evidence clears the approval and starts a new thread. A stale decision receives a conflict response.

### Governance evidence

| Layer | What to prove |
| --- | --- |
| Identity | Which named human created and approved the revision, and which workload invoked the ledger. |
| Data | Which original page and record supplied a field, what could leave the sandbox, and how reference data was validated. |
| Model | Which model and prompt version produced the extraction or explanation and how that combination passed evaluation. |
| Policy | Which findings and policy version allowed or blocked an action. |
| Agent runtime | Which tools a step can call, how it resumes, and why an approved revision cannot post twice. |
| Operations | How an operator can observe a failure, freeze posting, retry and reconstruct the result. |

## Acceptance, rollout and limits

- Run the relevant API and browser tests in isolated Docker project volumes. Start with manual approval, enable local extraction, then add the chosen hosted profile. Keep independent approval active through Phase 3.
- For Phase 3, confirm an embedded-text PDF and a scan populate the same key fields, an unreadable total reaches correction, and captured model and trace data contain no seeded account number. Run the live extraction and summary smoke test as a separate check.
- For Phase 4, verify a PDF and its rescan compete for one approval slot, confirm the ledger rechecks current reference data, and compare routes and reason codes against the [40-invoice reconciliation report](evaluation/phase4.json).
- For later phases, test altered beneficiaries, duplicate documents, missing receipts, expired approvals, concurrent retries, a provider outage, service authorization and an operator freeze. Compare every result against expected status and ledger count.
- Evaluate with synthetic samples kept separate from prompt examples. Compare exact critical-field accuracy to the PDF-text-only baseline. Report missing and incorrect fields explicitly. Check auto-post precision and eligible coverage only when the payment policy phase is approved.
- This sandbox accepts one INR invoice per seeded purchase order. It uses a small set of synthetic layouts and fake beneficiary data. The next phase of testing can broaden layouts, taxes, OCR quality and reconciliation coverage.

[LangGraph approvals](https://docs.langchain.com/oss/python/langgraph/interrupts) · [Cedar authorization](https://docs.cedarpolicy.com/auth/authorization.html) · [Dogwood](https://github.com/dogwood-policy/dogwood) · [MLflow prompt registry](https://mlflow.org/docs/latest/genai/prompt-registry/) · [OpenMetadata deployment](https://docs.open-metadata.org/latest/quick-start/local-docker-deployment)
