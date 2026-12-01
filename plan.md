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
| 6. Identity, policy and runtime governance | Implemented: Keycloak roles, SPIRE JWT-SVIDs, read-only Infisical gateway credentials, Cedar authorization, node tool permissions, and a live Dogwood gate at posting. Verified freeze, denied tools, stale approvals, and one authenticated posting. |
| 7. Data and model lifecycle | Great Expectations validates vendor/order batches before writes. OpenMetadata records owners, restricted columns and nested amount lineage. MLflow versions prompts; signed held-out reports and DeepEval gate approved releases, including Gemini. |
| 8. Operations and demonstration | Link ledger events, policy decisions, model traces and run IDs. Observe failures in Grafana and Langfuse. Reconstruct one posting from the ledger reference and demonstrate recovery while preserving exactly one posting. |

Phases 1–7 are implemented independently. Phase 8 is authorized and implemented through its operations overlay. The Phase 7 launcher adds the lifecycle overlay; it does not enable Langfuse, Prometheus, Grafana or ClickHouse. The Phase 6 launcher remains available without these lifecycle additions.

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
    Keycloak[Keycloak human identity] --> API
    SPIRE[SPIRE workload identity] --> Ledger
    Vault[Infisical secrets via launcher] --> Gateway
    Policy[Cedar policy and Dogwood temporal rules] --> API
    Policy --> Ledger
    Graph[LangGraph checkpoints and approval interrupts] --> API
    Loader[Seed loader and Great Expectations] --> Postgres
    Postgres -. catalog and lineage .-> Catalog[OpenMetadata · PostgreSQL · Elasticsearch]
    Registry[MLflow and DeepEval] -->|approved prompts| API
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
| Agent and authorization | LangGraph, Cedar, Dogwood | Saved review interrupts, fixed node tool scopes, service authorization and a temporal gate at posting. |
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

### Phase 6 enforcement and deployment

Run `python -m tooling.phase6` after bootstrap. It uses `compose.yaml`, `compose.governance.yaml`, and `compose.orchestration.yaml`, with ports 3106 for the console, 8106 for the API, and 8186 for Infisical. Add `--models` to include Presidio and LiteLLM with the Gemini overlay. `--check` validates the Compose configuration; `--no-build` reuses existing images. The dedicated identity image installs SPIFFE dependencies without enabling Phase 7 libraries.

1. **Human identity:** Keycloak issues RS256 tokens for clerk, approver, auditor and operator. The API validates signature, issuer, audience, expiry and exactly one finance role. Approval stores the immutable Keycloak subject ID; Cedar requires a separate uploader/editor and approver.
2. **Workload identity:** SPIRE attests the local API UID 10021 as `spiffe://custodian.local/poster` and the ledger UID 10022 as a separate workload. The API obtains a short-lived JWT-SVID for audience `custodian-ledger`. The ledger validates it through its own Workload API connection, checks the poster subject, and audits denied callers without recording tokens. The backend database role cannot insert ledger rows.
3. **Secrets:** the local Infisical bootstrap creates a project, a machine identity with project-viewer access, and Universal Auth credentials. For Gemini startup the launcher fetches the provider key using this identity and supplies the gateway environment. The secret is seeded once; rotation happens in Infisical. Bootstrap material stays under ignored `.local`; the initial provider key remains in ignored `.env`. The tested Infisical image is pinned by digest because its API uses the v2 workspace and v3 raw-secret routes.
4. **Tool controls:** graph nodes run in explicit scopes. Extraction gets `read_document` and `extract_fields`; verification gets `verify_invoice`; the summary gets `explain_checks`; review has no tools; posting gets `post_payment`. Both ledger submission and local posting helpers reject an incompatible scope and record a denial. These are permissions around a fixed trusted graph, not a sandbox for arbitrary agent-generated Python.
5. **Temporal authorization:** immediately before posting an independently approved revision, the ledger loads recorded approval events and asks the internal Dogwood service to replay them. The policy must find an approval for the same invoice and revision. Old approvals cannot authorize a new revision. A policy error, timeout or denial leaves the invoice queued. The audit records the rule, policy hash, revision, approval history and verdict. The database revision check, freeze check and payment uniqueness still apply in the same financial transaction. Replay timestamps express event order; this rule does not implement approval expiration.
6. **Restricted processing and operations:** OCR runs without capabilities on an internal-only document network, with a read-only filesystem, bounded temporary storage, and CPU, PID and memory limits. Only the operator can freeze payments. A freeze is rechecked at the posting boundary; a later edit clears prior approval and creates a new workflow thread. Posting remains a local ledger transaction.

`python -m tooling.verify_governance` tests the live stack and writes `docs/phase6-verification.json`. Its reserved synthetic invoice must not already be posted in that sandbox. The test deliberately retains its payment and evidence. Unit tests cover identity claims, wrong node tools, temporal denial and outage; the existing workflow tests cover restart, rejection, stale revision and concurrent retry. Independent approval stays enabled for all eligible invoices.

This deployment uses Keycloak's local password grant and SPIRE's single-host UID attestation. Production browser login, stronger attestation, TLS between services and secrets delivery without gateway environment variables require deployment-specific work. The presence of these controls is not a claim of regulatory certification.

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


## Phase 7 data and model lifecycle design

`compose.lifecycle.yaml` adds a dedicated lifecycle image, a Great Expectations-enabled migration, MLflow with PostgreSQL state and a persistent artifact volume, and an isolated certification container. It extends the existing Phase 6 project. The separate OpenMetadata deployment is generated from a checksum-verified upstream release and connects to the business network through a catalog reader account. The lifecycle images include no Langfuse dependencies. Dependency layers are reusable across source changes.

### Reference data gate

`fixtures.seed(rows, vendors)` validates the complete batch before opening its write transaction. Great Expectations checks required/non-null fields, vendor and order keys, beneficiary formats, allowed vendor references, compound vendor/invoice uniqueness, and positive bounded integer paise. Cross-record checks require each row's beneficiary to match its approved vendor. A malformed vendor or order rejects the whole batch. Successful seed writes and their sanitized validation event share the transaction. The audit carries engine/version, counts and the batch digest, rather than account values.

### Catalog and payment lineage

OpenMetadata receives table/column definitions, an owner and restricted-column tags, not invoice contents. Its nested `invoices.fields.amount` column maps to `ledger.amount`. Vendor beneficiary maps to ledger beneficiary; purchase-order and service-receipt mappings document the financial checks. The publisher is idempotent. `tooling.metadata trace --reference PAY-...`, executed inside the API container, joins a real posting to its invoice revision, original document digest, field evidence, approver and recorded model versions. Schema lineage plus the run-specific evidence identifies the source of an actual payment field.

### Candidate evaluation and release

The held-out corpus contains 40 synthetic invoices and 36 legible totals. Its fingerprint covers file bytes and labels. Current policy requires independent approval for all eligible invoices: 12 review, 24 hold, four correction. The earlier target auto-pay labels are not used to certify the current policy.

1. Register candidate templates as immutable MLflow prompt versions without changing `approved` aliases.
2. Pin both candidate versions in the isolated evaluator. It creates a disposable database, clears production ledger/workload credentials and evaluates current orchestration through HTTP. No evaluation can issue bank transfers.
3. Compare critical fields and model-disagreement flags against labels; compare route, risk band and reason codes. DeepEval ExactMatchMetric supplies a separate exact-check result. No external judge model is required. Outbound provider requests are checked for seeded sensitive identifiers without retaining payloads in the report.
4. Sign the result with the local evaluation key and log it as an MLflow artifact. Bounded retries apply to infrastructure failures; a wrong model answer remains a quality failure. A signed full-corpus report can be resumed only with the same corpus, pinned prompts, model and policy. Retained cases keep their source run ID, all exact metrics are recomputed, and only infrastructure failures are rerun.
5. Promotion verifies the signature and recomputes acceptance from the case-level evidence. It requires the current policy/corpus, all 40 distinct files, at least 95% critical-field accuracy, exact routing/risk/reasons, no automatic postings or privacy leaks, and both pinned prompts exercised on every legible invoice. It also requires a passing DeepEval result and matching immutable template hashes.
6. Log the reviewed certificate, record the evaluated provider/model on the prompt version, then move `approved`. Application requests load this alias and reject a provider/model configuration that has not been certified. A failed candidate leaves the previous alias unchanged. The local operator remains trusted to administer MLflow and the signing key.

The acceptance demonstration includes malformed-vendor rejection without database changes, an auditor following a ledger amount to source evidence, a deliberately incorrect total prompt failing evaluation, and the approved prompt staying active. The launcher enables only data/model lifecycle additions. Phase 8 dashboards, trace collection and alerting are enabled through a separate operations overlay.


## Phase 8 operations and audit design

`tooling.phase8` composes all prior layers plus `compose.operations.yaml`. The API uses an operations image derived from lifecycle dependencies, so certified prompt loading and SPIFFE identity remain active. The separate overlay avoids replacing the Phase 7 MLflow configuration. Monitoring stores metrics in Prometheus, dashboards in Grafana, and redacted model observations in Langfuse with ClickHouse, Redis and the trace bucket.

The invoice UUID is also the Langfuse trace ID. Invoice policy and posting events carry that run ID. Payment lookup resolves the UUID from the ledger reference; `tooling.audit` joins source evidence, revision, approver, model/prompt metadata and executing workload. Each archived event must match the database event bytes and have an unexpired COMPLIANCE lock and a concrete object version. Archive writes use create-only preconditions and read back the stored bytes before setting the database flag. PostgreSQL posting and audit insertion remain atomic.

Metrics include current invoice counts by state, durable posting count, payment freeze, provider latency/failures, trace setup failures and archive backlog. Labels never contain invoice IDs or beneficiary values. Prometheus rules flag provider errors, a sustained review backlog, sustained unarchived events, unavailable API and a payment freeze. Grafana provisions seven panels from source. No messages are sent to external recipients.

The acceptance script `tooling.verify_operations` uses an unused synthetic reference invoice. It stops and restores LiteLLM in a finally block; verifies provider_error and a firing alert; recovers the same run; freezes payments; approves independently; restarts the API while queued; unfreezes in a finally block; concurrently retries twice; verifies one posting; reconstructs all archive versions; attempts a version-specific delete expecting a WORM protection error (403 AccessDenied or 400 InvalidRequest, depending on the server build); reads a Langfuse trace and validates dashboards. Regression tests cover archive corruption, expired locks, version requirements, retry verification, and trace failure isolation/privacy.

Operations are local and payments simulated. Seven-day retention is an educational setting. Alert notification routing, remote backup, production identity deployment, provider retention agreements and organizational compliance approval remain deployment work.

Optional risk summaries are recoverable through an authorized invoice retry. The retry preserves the verified route and existing approval checkpoint. It never grants approval or changes eligibility. Summary writes check the current invoice revision and status before persisting.

Phase 8 verification completed: 74 regression tests and one additional summary recovery test passed. All five Prometheus rules validated. All ten live acceptance checks passed; see docs/phase8-verification.json. Verified payment: PAY-CB1359D61A674624. Both extraction and risk used certified prompt version 1. The local catalog is temporarily stopped to fit the operations demo in the available Docker memory; its volumes are retained.
