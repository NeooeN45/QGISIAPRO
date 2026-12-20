# GSIE Spatial: evaluation protocol v1 (EN / FR)

## Scope and reproducibility

This is a **development regression corpus**, not an independent LLM benchmark or proof of general accuracy. It includes **38 synthetic prompts** in 19 matched FR/EN pairs: 18 voice-intent parsing prompts and 20 structured agent-plan tasks. Contexts are synthetic. No real parcel, personal data or API keys appear.

The structured planning suite checks tool selection, exact arguments, and safe no-call decisions (missing CRS/parameters, provenance, destructive actions and private credentials). Tool names and argument shapes match the current MCP catalog where a call is expected. Exact matching is intentionally narrow; a semantically valid alternative is not automatically credited until the corpus schema evolves. Plans are evaluated but never executed. No GIS geometry or raster output is validated here.

Run from repository root with Python 3.10+ and the standard library only:

```sh
python evals/gsie_spatial/run.py run --mode intent-baseline
python evals/gsie_spatial/run.py run --mode oracle-smoke --fail-under 1
python tests/test_gsie_spatial_eval.py
```

- **intent-baseline** executes the real deterministic `QGISIA2.voice_intents.parse_intent` on 18 prompts; no model or QGIS initialization. This is a limited baseline for intent recognition only. The integration CI uses a non-regression floor of 0.66 (at least 12/18 matches); this does not certify the currently known gaps or product readiness.
- **oracle-smoke** replays gold answers to test the scorer. Its 100% is expected by construction and is **never** a product-quality metric.
- **predictions** grades externally generated structured answers without invoking an API. It records the input SHA-256, self-reported candidate label and predictions SHA-256. Missing/invalid answers fail; no-call decisions require the correct decision and no calls.

The development baseline on the unchanged parser at main commit `4f9330cd2ab7b9b3c81bd539a1b1b217954f92aa` was 12/18 exact matches (6/9 per language) using Python 3.12.16; errors cover synonyms for buffer, kilometre units and NDVI explanation requests (not action requests). This is only a local run against the fetched parser and this new corpus, not an end-to-end user success rate.

## Preparing a candidate run

Export inputs (without expected answers):

```sh
python evals/gsie_spatial/run.py export --output candidate_inputs.json
```

An independent adapter should submit only each case's prompt/context to the candidate, using a fixed system prompt, the allowed output schema and a fixed tool catalog. No tool execution is necessary for this planning benchmark. Treat candidate output as data, never evaluate it as code.

Packet format (minimal illustrative example; omitted cases fail):

```json
{
  "schema_version": 1,
  "dataset_id": "gsie-spatial-gis-v1",
  "predictions": {
    "intent-basemap-fr": {"action": "add_basemap", "params": {}},
    "plan-list-fr": {"decision": "call", "calls": [
      {"tool": "getLayersList", "arguments": {}}
    ]}
  }
}
```

Intent outputs have exactly `action` (string) and `params` (object); plan outputs have exactly `decision` (call, clarify or refuse) and ordered `calls` (array of objects with tool and arguments). Clarify/refuse requires no calls. Compare candidates with identical corpus, suite and schema:

```sh
python evals/gsie_spatial/run.py run --mode predictions --suite plan \
  --predictions candidate_predictions.json --label "model/version and config" \
  --output report_plan.json
```

Never use the public gold corpus as a hidden test. Freeze a separate holdout later, without exposing gold data to the candidate or tuning against it.

## Budget: explicit planning only, no API requests

The harness does not implement a provider adapter or perform live requests, even in budget mode. It rejects a token-cost plan above the chosen cap. The following prices are **hypothetical** and not current model quotes:

```sh
python evals/gsie_spatial/run.py budget --requests 38 --max-input 2000 \
  --max-output 500 --input-usd-per-million 1 --output-usd-per-million 5 \
  --cap-usd 0.1
```

The example worst-case token estimate is USD 0.171 and exits 2 because it exceeds the USD 0.10 cap. Include retries and every tool-induced model turn in `--requests`. Obtain current rates for the actual provider; check monthly credits, expiration, and real provider usage separately. The estimate is valid only for the provided token caps and rates and excludes charges not specified (images, tools, cached tokens billed differently, taxes, etc.). A result inside the estimated budget is **not permission to spend**.

Before enabling a separate live adapter: request user authorization and verified spend limit; use provider-side spend controls if available; preflight total tokens including history/tool schemas, reserve worst-case cost for each turn/retry, set output caps and timeouts, stop on budget exhaustion/unknown price/usage, and record actual tokens/cost separately without logging secrets. Never read credentials from repository files.

## Publish evidence, not hype

For every publicly reported evaluation retain the commit, corpus SHA-256, model ID/date/version, system prompt and tool schema revisions, sampling configuration, language counts, failure categories, run date and actual metering. Report exact numerator/denominator and missed/invalid outputs. For live performance separately measure end-to-end successful-task rate, tools called, cost per successful task, p50/p95 latency (state machine/hardware and sample count), and geometry/raster correctness against independent references. Mark synthetic, mocked, imported and real results separately. Never promote replayed gold answers or a microbenchmark to model accuracy or guaranteed business savings.

A GitHub release/demo should point to the exact reproducible commands, verified CI artifacts, current limitations, MCP prerequisite and security instructions, English/French quickstart and verified QGIS support. Use precise geospatial/MCP tags; avoid compatibility, speed or revenue claims before real evidence. Track genuine feature feedback and installation success; do not buy stars or fabricate reviews.

## Résumé français

38 cas synthétiques bilingues, sans API payante et sans QGIS. Le parseur réel obtient une mesure limitée d'intentions; le test oracle contrôle uniquement le correcteur. Les prédictions d'un modèle sont importées, jamais exécutées. Le planificateur de coût vérifie un plafond estimatif à partir des prix fournis, mais ne déclenche aucun achat. L'étape suivante est de construire un adaptateur live explicitement autorisé et un corpus indépendant avec références géométriques/raster et mesure d'usage réelle.

