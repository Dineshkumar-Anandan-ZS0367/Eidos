# BOQ Copilot: agent-planned, unit-aware computation

*Fix F7 of [`BOQ_DATA_SUFFICIENCY_REVIEW.md`](BOQ_DATA_SUFFICIENCY_REVIEW.md). Code: `src/eidos/copilot/compute.py`.
Seed: `config/seed/copilot/compute.yaml`. Tests: `tests/copilot_compute/`.*

Many BOQ / MTO cells cannot be **read** from the documents; they have to be **computed**:

- tank plate weights (π·(D+t)·h·t·ρ per shell course, annular rings, roof plates);
- civil areas and volumes from drawing dimensions (L×B, L×B×D, perimeter × height − openings);
- piping quantities derived from other rows and attribute columns (gaskets = joints, stud bolts = joints × bolts per joint).

The rule is the same everywhere: **nothing domain-specific is in code.**

- The **reasoning model plans** each computation while it reads the row.
- **Code executes** the plan deterministically, with dimensional analysis.
- **Constants and reference data are configuration**: DB rulesets, editable in Admin, and cited on every answer that uses them.
- A value found nowhere is a **recorded gap**. It is never guessed, and a missing value is never 0.

## 1. Where it sits in the per-requirement graph

```
plan -> retrieve -> census -> compute_plan -> cache --hit--> persist
                                               | miss
                                               +-- census count ------------------> compute -> validate -> persist
                                               +-- computation planned -> compute_fill --filled--> compute
                                               |                              | gap          | cell not answered yet
                                               v                              v              v
                                          adjudicate <------------------------+            defer (runner retries)
                                               +-> (investigate) -> compute -> validate -> persist
```

- **`compute_plan`** runs after the census. The model is asked only when all of these hold:
  - the policy is enabled;
  - the planner intent is one of the policy `intents` (length, area, volume, weight, quantity, count);
  - the census did not count the row (census counts always win, and their flow is unchanged).

  When the model answers `needed: false`, or planning is disabled or fails, the state is untouched. The flow is then exactly the previous one.
- **`compute_fill`** fills the variables (section 4).
  - When every variable is filled, it hands calc one *calculated* candidate.
  - On a **gap** it falls back to normal adjudication (`fallback_adjudicate_on_gap`), so a direct read still wins. If that finds nothing either, the answer records the missing inputs.
- An **invalid plan** (for example a dimension mismatch) is never filled. Adjudication still runs. When it finds no value, the plan's error becomes the answer's reason, with status `needs_review`.
- A run option `compute: false` (`runner.PUBLIC_OPTIONS`) switches computation off for one run.

## 2. The plan (`ComputationPlan`)

```python
class ComputationVariable(BaseModel):
    description: str = ""
    unit: str | None = None          # a unit of the registry; None / "" = dimensionless
    source: Literal["evidence", "cell", "attribute", "constant", "reference"]
    sub_question: str | None = None  # evidence: what to look up
    ref: Any = None                  # see the table below

class ComputationPlan(BaseModel):
    needed: bool = True
    expression: str = ""             # e.g. "pi * (D + t) * h * t * rho"
    variables: dict[str, ComputationVariable] = {}
    output_unit: str | None = None
    assumptions: list[str] = []
    rationale: str = ""
```

| source | `ref` | filled from |
|---|---|---|
| `evidence` | – (`sub_question`) | Retrieval plus an extraction call that cites evidence handles (section 4) |
| `cell` | Handle `S1..Sn` of a sibling row. After validation it becomes `{sheet, row, item_code, description}` | The other requirement's current answer in the same location / revision column, or the numeric value already in that workbook cell |
| `attribute` | Attribute name (`size_inch`, `rating`, `length` ...) | `req.attributes._typed` (section 6) |
| `constant` | Constant key | Ruleset `copilot_constants` |
| `reference` | `{table, column, match: {column: value \| "attr:<name>"}}` | Ruleset `copilot_reference_tables`. Exactly one row must match |

**Prompt.** The prompt is `copilot_computation_planner` (version 1, JSON schema `PLAN_OUTPUT_SCHEMA`). The model receives:
- the requirement: description, item code, unit, parent context, attribute columns raw and typed, remarks, dimension kind / label, identifiers;
- the row unit and its dimension;
- the configured constants (key, value, unit, description) and reference tables (key, columns, description);
- up to `max_siblings` other rows of the sheet (handle, row, item code, description, unit, attributes);
- the known unit codes with their dimensions.

**Validation before use** (`validate_plan`). Each of these makes the plan **invalid**:
- the expression parses inside the whitelist;
- every name it uses is declared (or is `pi`);
- every unit is known and has dimension exponents;
- a cell reference names a sibling row and is not the row itself;
- a reference has `{table, column}`;
- `output_unit` has the row unit's dimension;
- **the expression's dimension, computed from the declared units, equals the row unit's dimension.**

These are only **warnings**, which become gaps when the variables are filled:
- a constant, table or attribute that is not configured or not present;
- a declared variable that is not used (it is dropped).

**Cache.** The plan is stored in the plan cache (`copilot_query_plan_cache`, `plan.kind = "computation"`).
- The key is `caches.plan_key(...)`, a 64-character sha256, over:
  - the planner's normalized requirement inputs, **without the location label** (the recipe of a row is the same in every location column, and cell references resolve within the same column);
  - the sheet;
  - a hash of the sibling listing;
  - the configured constant and table keys;
  - the plan schema version, the prompt version and the model.
- A `needed: false` answer is cached too.
- The cached body is re-validated on every hit.

## 3. Evaluator (`parse_expression`, `evaluate`, `execute`)

**Whitelist** (Python `ast`; everything else is rejected with `ExpressionError`):
- numbers (int or float, never bool or str);
- names (identifiers, no dunder);
- `+ - * / **` and unary `- +`;
- parentheses;
- calls of `sqrt ceil floor round min max sum abs`, with positional arguments only (`sum(a, b, c)` is variadic);
- the built-in name `pi`.

Rejected, among others: attribute access, subscripts, lambdas, comprehensions, comparisons, boolean operators, `if` expressions, strings, keyword or starred arguments, any other call (`__import__`, `open` ...), `//`, `%` and `@`.

**Limits** (policy):

| setting | default |
|---|---|
| `max_expression_chars` | 400 |
| `max_nodes` | 120 |
| `max_depth` | 16 |
| `max_power` | 6 (bound on the absolute value of an exponent) |
| `max_abs_value` | 1e15 (any intermediate value) |
| `max_variables` | 12 |

Results must be finite. Division by zero and negative square roots are errors.

## 4. Dimension algebra

**Units.** Every unit has a factor to **coherent SI** and base-dimension exponents (`L` length, `M` mass, `T` time).
- Counts and ratios are dimensionless: `Nos → {}` and `% → {}` (factor 0.01).
- The exponents come from the unit's own `dims`, or from the `dimension_exponents` block of ruleset `copilot_units` (version 2) for its dimension name:
  - length {L:1}, area {L:2}, volume {L:3}, mass {M:1};
  - density {M:1, L:-3}, linear_mass {M:1, L:-1}, areal_mass {M:1, L:-2};
  - count, ratio and dimensionless {}.
- `units.si(raw)` returns `(factor, exponents, code)`.
  - It tries registered spellings first.
  - Then it composes registered parts: `t/m^3`, `kg*m`, `mm2`.
  - An unknown unit, or one without exponents (`LS`, `lot`), raises `UnitError`. It is never guessed.

**Evaluation.**
1. Every input converts to SI and carries its exponents.
2. An input whose actual unit has a different dimension from the unit the plan declared is an error. For example, a "thickness" read as kg is refused.
3. Operations:
   - `+ -`, `min`, `max`, `sum` need equal dimensions;
   - `*` adds exponents and `/` subtracts them;
   - `**` needs a dimensionless exponent and multiplies the exponents;
   - `sqrt` halves the exponents;
   - `ceil`, `floor` and `round` need a dimensionless argument (rounding a length depends on its unit: divide by a spacing first).
4. Numbers written in the expression are dimensionless. A dimensioned constant must be a variable.
5. The result's dimension must equal the target unit's dimension (the row unit). Then the result is divided by the target factor.
6. A **mismatch is a `ComputeError`**, and the answer becomes `needs_review` with the reason, for example "the expression gives L^2, the target unit MT is M". It is never coerced.

**Worked example** (tests): D = 30 m, h = 2000 mm, t = 8 mm, ρ = 7850 kg/m3 (constant).

```
π · (30 + 0.008) · 2 · 0.008 · 7850 = 11 840.678 kg  ->  11.840678 t
```

## 5. Filling the variables (`fill_variables`)

- **evidence**
  1. One retrieval per evidence variable, with its sub-question as the query (`variable_plan`; at most `max_variable_retrievals`; cached like any retrieval).
  2. The results are interleaved with the row's own evidence and deduplicated, up to `max_evidence` handles.
  3. **One** extraction call (prompt `copilot_computation_inputs`) returns `{name, value, unit, evidence_handles}`. It follows the adjudication's citation discipline:
     - every value cites known handles;
     - the number must be **written in a cited handle** (`require_value_in_evidence`);
     - its unit must have the declared dimension.

     A value without a unit takes the plan's unit and is recorded as an assumption, plus a validation warning (`unitless_evidence: assume_declared`; set it to `gap` to refuse such values).
  4. Anything else is a gap.
- **attribute**: the typed column. Its number and unit are used; a column without a number is a gap.
- **cell**
  - The referenced row's requirement in the same location / revision column provides its numeric `existing` workbook value (when `use_existing_cell_values`), or its current answer: the engineer's correction first, and only answers whose status is in `cell_input_statuses` (supported, calculated; approved always).
  - When the cell has no answer yet and the run defers dependencies, the requirement is **deferred**.
  - Otherwise it is a gap: *missing* when the cell is unanswered or not found, *review* when the answer needs review or conflicts.
- **constant / reference**: read from the ruleset. A key, table or row that is not configured is a gap of kind *config*.

**Gap kinds and their effect** when no direct read is found either (`apply_to_answer`):
- `missing`: the answer is `not_found`, with `validation.calc.missing_fields = ["missing input X: ..."]`.
- `config` / `review`, an invalid plan, or a dependency cycle: a calc error of kind `compute`, so the answer is `needs_review` and its reasoning names each missing input.

## 6. Spreadsheet understanding: typed attribute columns

`requirements.build_requirements` now also stores `attributes._typed`: every attribute column of the approved schema as `{value, unit?, kind, raw}`. The typing comes from ruleset `copilot_attribute_types` (`units.typed_attributes`):
- `size_inch "1 1/2"` → 1.5 in;
- `size_mm "40"` → 40 mm;
- `rating "150#"` → 150;
- `length "450 mm"` → 450 mm;
- `material` and `schedule` stay text.

The raw strings are unchanged. Keys starting with `_` are excluded from:
- the plan-cache inputs (`caches.norm_attrs`), so plan keys do not change;
- the planner's identifier texts;
- attribute constraints.

The schema-agent prompt `copilot_schema_proposal` **version 2** tells the model that rows may be computed from attribute columns and other rows, so specification columns must be roles `attribute`, never targets.

## 7. Dependencies between cells (runner)

1. **First pass.** Requirements whose cell inputs are not answered yet return `deferred` (nothing is persisted).
2. **Further passes.** At most `max_dependency_passes`, each logged as a `dependency_pass` run event. Each pass retries the deferred requirements, and the passes continue while a pass answers at least one.
3. **Final pass.** What is left runs once more without deferral (event `dependency_final`).
   - `compute.find_cycles` (Tarjan) marks every requirement on a cycle. Those run first and become `needs_review` with "dependency cycle: Sheet!D5 -> Sheet!D6 -> Sheet!D5".
   - The others record the unanswered input as a gap.
   - A plan that references its own row is invalid at validation time.

Pause and kill still stop at checkpoints. Deferred requirements are not persisted, so a resumed run picks them up.

## 8. Provenance, validation, caching

**The calculation record** (`answer.calculation`, `operation: "expression"`):

```json
{"operation": "expression", "expression": "pi * (D + t) * h * t * rho", "formula": "...",
 "inputs": [{"name": "D", "label": "tank nominal diameter", "value": 30, "unit": "m", "source": "evidence",
             "evidence_index": 0, "evidence_indexes": [0]},
            {"name": "rho", "value": 7850, "unit": "kg/m3", "source": "constant", "constant": "density_carbon_steel",
             "citation": "typical carbon steel ..."},
            {"name": "j", "value": 12, "unit": "Nos", "source": "cell", "cell": "Sheet1!D6", "requirement_id": "...",
             "cell_status": "supported", "confidence": 0.78}],
 "conversions": [{"name": "h", "from": {"value": 2000, "unit": "mm"}, "to": {"value": 2, "unit": "L (SI)"}, "factor": 0.001}],
 "dimension_check": {"status": "passed", "result_dimension": "M", "target_unit": "t", "target_dimension": "M"},
 "si_result": 11840.678, "result": {"value": 11.840678, "unit": "t"}, "output_unit": "t",
 "declared_units": {"D": "m", "h": "mm", "t": "mm", "rho": "kg/m3"}, "assumptions": [...], "rationale": "...",
 "plan_key": "..."}
```

- **Evidence.** Evidence inputs are stored as answer evidence with role `calc_input` (`extracted.variable`).
- **Cell provenance.** `provenance.normalize_calculation` keeps the input names and their `source / constant / reference / attribute / cell / citation / assumption`. Its display substitutes the values by name, for example `pi * (30 m + 8 mm) * 2000 mm * 8 mm * 7850 kg/m3 = 11.840678 t`.
- **arithmetic_check.** `calc.arithmetic_check` re-derives the result from the recorded inputs with `compute.recompute`, using the same evaluator and the declared units.
- **evidence_sufficient.**
  - An evidence input needs usable evidence.
  - A constant, reference, attribute or cell input needs its citation key.
  - A computation whose inputs are all cited config or cells is sufficient without document evidence.
- **Confidence.** The weakest input × `factor_calculated`. The strength of a non-evidence input comes from `input_source_strength` of the compute policy. A cell input is also capped by the confidence of the answer it was read from.
- **Answer cache.** For a computed row, the answer-cache key also contains the computation plan key and `compute.config_fingerprint()` (policy, constants, tables). A row that reads other cells is never served from the answer cache.

## 9. Configured vs planned

| Configured (DB rulesets / prompts, Admin-editable, cited) | Planned by the agent per row |
|---|---|
| `copilot_compute_policy`: on/off, intents, evaluator limits, evidence discipline, cell statuses, passes, input strengths | whether the row is computed (`needed`) |
| `copilot_constants`: universally standard constants with a source note | the expression |
| `copilot_reference_tables`: standard tables (seeded **empty**) | the variables, their units, sources, sub-questions and references |
| `copilot_units` v2: units, SI factors, dimension exponents | the assumptions and the rationale |
| `copilot_attribute_types`: attribute column typing | |
| Prompts `copilot_computation_planner`, `copilot_computation_inputs`, `copilot_schema_proposal` v2 | |

Values the documents must state (diameters, thicknesses, room sizes, counts) are **never** configuration. They are evidence variables.

### How an admin adds a reference table

1. In Admin > Rulesets, open `copilot_reference_tables` and save a **new version**. The highest active version is used. Never edit a version in place.
2. Add one entry per table:

   ```yaml
   - key: bolts_per_flange_joint            # what plans cite
     description: stud bolts per flanged joint by size and rating
     source: "ASME B16.5-2020, Tables ...; checked by <name>"   # cited on every answer that uses it
     columns: [{name: size_inch, unit: in}, {name: rating}, {name: bolts, unit: nos}]
     rows:
       - [2, 150, 4]                        # a list in column order, or {size_inch: 2, rating: 150, bolts: 4}
   ```

3. A plan then cites it as `{"table": "bolts_per_flange_joint", "column": "bolts", "match": {"size_inch": "attr:size_inch", "rating": "attr:rating"}}`. The match values compare numerically when both sides are numbers, else as normalized text. Exactly one row must match, or the input is a gap.
4. Entries with `example: true` (like the seeded format example) are never used.

Constants are added the same way in `copilot_constants`: `{key, value, unit, description, source}`. The table and constant keys are part of the plan-cache key, so adding one re-plans the affected rows.

## 10. Safety defaults

- **Off without the seed.** `DEFAULTS["enabled"]` is `False` in code, so a database without `copilot_compute_policy` behaves exactly as before; this keeps older fixtures free of extra model calls. `config/seed/copilot/compute.yaml` sets `enabled: true`. Every other default equals the seed, and `tests/copilot_compute/test_seed_matches_code_defaults` checks it.
- **The planner never fails a requirement.** A model error leaves the flow unchanged. A fill error becomes a gap.
- **Computation never overwrites a direct read.** It runs only when the agent says the row is computed. When it cannot complete, a direct read is still tried.
