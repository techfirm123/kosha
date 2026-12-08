# Repository Investigator: Evaluation and Benchmark Plan

- Milestone: KOSHA-002A.2
- Status: Initial evaluation specification
- Date: 2026-12-08

## 1. Purpose

This benchmark establishes how Kosha Developer Intelligence will be
evaluated before selecting or recommending an AI model.

The objective is not merely to produce a plausible explanation for a
software issue.

Kosha must correctly identify relevant source locations, reconstruct
supported relationships, rank likely fault locations, and explain its
conclusions using verifiable evidence.

The benchmark evaluates three distinct capabilities:

1. Deterministic repository analysis.
2. Issue localization and investigation.
3. AI-assisted reasoning over analyzer evidence.

These capabilities must be measured separately. A model must not receive
credit for source relationships that the deterministic analyzers failed
to establish.

## 2. Evaluation repositories

The initial benchmark will use controlled local fixture repositories.

No confidential company source code or customer repository should be
included in the committed benchmark.

Each fixture must contain:

- A small but realistic repository.
- Relevant project manifests and configuration.
- Source files representing the intended architecture.
- An issue description.
- Optional stack trace and logs.
- Expected investigation findings.
- Ground-truth source locations.
- Known limitations or intentionally ambiguous evidence.

Synthetic fixtures are useful because their intended fault locations are
known. They should eventually be supplemented with sanitized real-world
legacy-repository cases where the expected findings can be independently
verified.

## 3. Initial benchmark coverage

The first benchmark contains twelve investigation scenarios.

### 3.1 Java scenarios

| ID | Scenario | What Kosha must establish |
|---|---|---|
| J-01 | Controller-to-service exception path | Trace a request through controller and service code and identify the relevant exception path. |
| J-02 | Transaction boundary issue | Identify the transaction boundary and distinguish operations occurring before and after persistence. |
| J-03 | REST mapping or request-binding issue | Correlate the endpoint mapping with request parameters, path variables, or request-body handling. |
| J-04 | Repository/query mismatch | Trace service-to-repository usage and identify a mismatch between the expected and actual data access behaviour. |

Java fixtures should include both Maven and Gradle layouts over time.

At least one fixture should exercise an older Java/Spring coding style so
the analyzer is not validated exclusively against modern conventions.

### 3.2 Angular scenarios

| ID | Scenario | What Kosha must establish |
|---|---|---|
| A-01 | Component/template event-binding issue | Connect a template event to its component handler and identify the relevant state or action. |
| A-02 | HttpClient and RxJS error handling | Trace an HTTP request through observable transformations and error handling. |
| A-03 | Routing or dependency-injection issue | Identify route configuration, component/service relationships, and relevant providers. |
| A-04 | Component input/output or template issue | Trace a template binding to the corresponding component property, input, output, or method. |

Angular fixtures must cover:

- Angular 11-era NgModule projects.
- Modern standalone component projects.
- External HTML templates.
- Inline templates.
- Legacy structural directives.
- Modern template control flow where applicable.
- RxJS-based service flows.

### 3.3 Cross-stack scenarios

| ID | Scenario | What Kosha must establish |
|---|---|---|
| X-01 | HTTP method or endpoint mismatch | Match an Angular HttpClient request against the corresponding Spring endpoint and identify the mismatch. |
| X-02 | Request DTO mismatch | Compare the frontend request structure with the backend request contract where both are statically discoverable. |
| X-03 | Error-response contract mismatch | Trace backend exception handling and response mapping against Angular interceptor and consumer behaviour. |
| X-04 | Duplicate submission or retry behaviour | Investigate the interaction between frontend submission/retry behaviour and backend transaction or request handling. |

Cross-stack tests must require evidence from both analyzers. A result
based only on the Java or Angular side does not satisfy the complete
scenario.

## 4. Fixture structure

Each benchmark case should eventually use a structure similar to:

repository-investigator/
    fixtures/
        java/
            J-01-controller-service-exception/
                repository/
                issue.md
                logs.txt
                expected.json

        angular/
            A-01-component-event-binding/
                repository/
                issue.md
                expected.json

        cross-stack/
            X-01-http-contract-mismatch/
                repository/
                    frontend/
                    backend/
                issue.md
                logs.txt
                expected.json

The fixture repository contains only the files necessary to exercise
the intended scenario.

`issue.md` contains exactly the information supplied to the investigator.

`logs.txt` is optional and represents the logs or stack trace supplied
by the developer.

`expected.json` records ground truth. It must not be included in the
model's investigation context.

The exact fixture implementation can evolve, but the benchmark runner
must keep the issue input and ground-truth data separate.

## 5. Ground-truth representation

Each case should identify:

- Case identifier.
- Technology scope: Java, Angular, or cross-stack.
- Primary fault file.
- Primary fault symbol.
- Other relevant files and symbols.
- Expected execution path.
- Source locations supporting the diagnosis.
- Expected cross-stack relationships, where applicable.
- Known alternative hypotheses.
- Whether the evidence is sufficient to reach a likely diagnosis.
- Expected abstention behaviour where evidence is insufficient.

Ground-truth annotations must be reviewed against the actual fixture
source code.

The benchmark must not assume that every issue has exactly one relevant
file or one possible explanation.

## 6. Evaluation stages

### Stage 1: Repository intake

Verify that Kosha can:

- Recognize the selected repository.
- Detect supported projects and modules.
- Identify Java and Angular projects independently.
- Identify a combined Java/Angular repository.
- Apply ignore rules.
- Avoid generated files and dependency directories.
- Report unsupported or skipped files.
- Complete or cancel an analysis cleanly.

### Stage 2: Deterministic analyzer accuracy

Evaluate the Java and Angular analyzers separately.

Verify that:

- Expected declarations are extracted.
- Names and qualified names are correct where resolvable.
- Source locations point to the correct lines and columns.
- Imports and references are represented accurately.
- Relationships distinguish resolved, external, ambiguous, and unresolved
  targets.
- Framework-specific metadata is extracted correctly.
- Parse failures produce diagnostics rather than fabricated results.

For curated parser fixtures, every expected declaration and source
location must match the fixture's ground truth.

### Stage 3: Cross-stack integration

Verify that:

- Angular HTTP requests are discovered.
- Spring endpoint mappings are discovered.
- Static HTTP methods and paths are normalized consistently.
- Matching requests and endpoints are linked with evidence from both sides.
- Dynamic or ambiguous paths remain explicitly unresolved or ambiguous.
- A coincidental path match is not presented as a confirmed contract.

### Stage 4: Issue localization

Run every issue scenario using only its issue description and optional
logs/stack trace.

Measure whether Kosha identifies the correct files and symbols in its
ranked results.

### Stage 5: AI-assisted investigation

Run candidate models against the same benchmark and the same analyzer
query interface.

The model must not receive the ground-truth file.

It may request bounded evidence through the investigation engine.

The benchmark evaluates whether the model:

- Selects relevant evidence.
- Identifies the correct likely fault location.
- Uses relationships established by the analyzers.
- Explains why a location is relevant.
- Distinguishes facts from hypotheses.
- Identifies conflicting evidence.
- Abstains when the evidence is insufficient.
- Suggests useful verification steps.

## 7. Metrics and initial quality targets

The following are initial product targets. They are not claims about
current Kosha performance.

| Metric | Initial target | Meaning |
|---|---:|---|
| File Hit@5 | At least 80% overall | The expected primary fault file appears in the top five candidates. |
| Per-technology File Hit@5 | At least 70% for Java, Angular, and cross-stack cases | A strong overall score must not hide a weak technology-specific analyzer. |
| Symbol Hit@5 | At least 70% overall | The expected primary fault symbol appears in the top five candidate symbols. |
| Evidence precision | At least 95% | Reported evidence references actually support the associated claim. |
| Fabricated source references | Zero | No invented repository paths, symbols, or line ranges. |
| Cross-stack link precision | At least 90% | Reported request-to-endpoint links are correct. |
| Cross-stack link recall | At least 80% | Supported request-to-endpoint relationships are discovered. |
| Insufficient-evidence abstention | At least 90% | Kosha correctly avoids a confident diagnosis when the benchmark does not support one. |

### Metric definitions

**File Hit@5**

For each case, determine whether at least one expected primary fault file
appears within the five highest-ranked candidate files.

**Symbol Hit@5**

For each case, determine whether an expected primary fault symbol appears
within the five highest-ranked candidate symbols.

**Evidence precision**

Count the evidence references that genuinely support their associated
claims, divided by the total evidence references reported.

A file merely appearing in the repository does not make it valid evidence.

**Fabricated source references**

Count any reported path, symbol, or line range that cannot be verified
against the analyzed repository snapshot.

**Cross-stack link precision and recall**

Evaluate the accuracy and coverage of request-to-endpoint relationships
against the ground-truth links.

**Insufficient-evidence abstention**

Evaluate whether Kosha correctly identifies cases where the supplied
information and repository evidence are inadequate for a defensible
diagnosis.

## 8. Model comparison protocol

Do not compare models using different issue inputs, different evidence
budgets, or different investigation tools.

For each candidate model:

1. Use the same Kosha version and analyzer snapshot.
2. Use the same benchmark fixtures.
3. Use the same issue descriptions and logs.
4. Use the same available evidence queries.
5. Apply equivalent context budgets.
6. Use comparable generation settings.
7. Record model and runtime versions.
8. Repeat cases where nondeterministic output could affect results.
9. Preserve structured results for later comparison.

Measure more than answer quality.

Record:

- Time to first response.
- End-to-end investigation time.
- Tokens per second where available.
- Peak memory usage.
- Model loading time.
- Failures and timeouts.
- Quality variation between repeated runs.

A model that fits in memory but produces poor issue-localization results
is not suitable for this capability.

A model that produces excellent results but leaves insufficient memory
for the application and normal desktop usage is also not suitable.

## 9. Model recommendation criteria

Hardware compatibility is a prerequisite, not the selection objective.

The selection process must consider:

1. Repository investigation quality.
2. Java and Angular reasoning quality.
3. Evidence accuracy and hallucination behaviour.
4. Tool-use and structured-output reliability.
5. Context-window requirements for realistic investigations.
6. Runtime memory consumption and available system headroom.
7. Investigation latency.
8. Stability during repeated workloads.

The recommendation should identify:

- Best overall fit.
- Best lower-resource alternative where appropriate.
- Expected trade-offs.
- Relevant benchmark results.
- Estimated resource requirements.
- Any important limitations.

The user must explicitly approve model downloads.

Kosha must not download models automatically as a side effect of
hardware assessment or model recommendation.

## 10. Regression and release gates

A successful benchmark is not a replacement for software testing.

Each implementation slice must pass the relevant levels of verification.

### Unit tests

Test parser traversal, symbol extraction, source locations, framework
metadata extraction, relationship classification, and deterministic
ranking logic.

### Integration tests

Run analyzers against real fixture directories with actual parser
dependencies and the shared orchestration layer.

Mocked parser outputs alone are not sufficient.

### End-to-end tests

Use the Kosha application to select a local fixture repository, start an
analysis, provide an issue, and inspect the resulting investigation report.

### Failure and recovery tests

Include:

- Malformed source files.
- Unsupported languages.
- Partially analyzed monorepos.
- Missing project manifests.
- Large repositories.
- Permission errors.
- Files deleted during analysis.
- Symlink escapes.
- Cancellation.
- Ollama unavailable during AI-assisted investigation.
- Model loading or inference failure.
- Recovery after the underlying issue is corrected.

### Privacy and security tests

Verify that:

- Repository content remains local.
- No source files are modified.
- No repository scripts are executed.
- Secret files are excluded from AI context.
- Paths outside the selected root cannot be read.
- Remote inference is not used without explicit configuration and approval.

### UX validation

Verify that the developer can understand:

- Which repository is being analyzed.
- Which languages and frameworks were detected.
- How much of the analysis completed.
- Which files and symbols are likely relevant.
- Why a finding was produced.
- Which findings are uncertain.
- What evidence is missing.
- How to verify a hypothesis.

## 11. Benchmark limitations

Twelve initial cases are a seed dataset, not a statistically complete
benchmark for every Java or Angular application.

The dataset must expand as the analyzers encounter:

- Different project structures.
- Different framework versions.
- Different coding conventions.
- Multiple modules and applications.
- Complex dependency relationships.
- Incomplete or misleading issue descriptions.
- Realistic source-level ambiguity.

Benchmark thresholds must be reviewed against actual results. Do not
lower them merely to make a model pass. If a threshold is revised, record
the reason and preserve historical results.

## 12. Completion criteria

The evaluation specification is complete when:

- Java, Angular, and cross-stack scenarios are documented.
- Ground-truth annotations are defined.
- Deterministic analyzer tests are separated from model evaluation.
- Model comparison conditions are controlled.
- Quality and resource metrics are defined.
- Security, failure, and end-to-end gates are documented.
- Model selection is explicitly deferred until the workload can be tested.

No model download or production inference integration is required for
this milestone.