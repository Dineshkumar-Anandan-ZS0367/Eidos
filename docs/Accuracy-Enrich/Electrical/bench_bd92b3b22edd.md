> **Withdrawn (audit `boq_bench.withdraw`).** This round ran before the noise check. Its dev "gain" was two Qty cells (D249, D274) that change between runs regardless of the patch, which only touches Remarks queries. The staged version was removed. See eval_report.md.

# BOQ bench bd92b3b22edd

- workbook `a78112be-f3cf-4ed3-93fe-2f189352e04a`, key `docs/Accuracy-Enrich/keys/electrical_key.csv`
- baseline ruleset versions {'agent': None, 'queries': None, 'validation': None, 'commercial': None}
- **261 key cells are not verified: this round cannot be promoted.**

## Failure groups (dev baseline)

| kind | field | section | n | agent statuses |
|---|---|---|---|---|
| abstained_without_proof | qty | distribution_board | 1 | {'CONFLICTING': 1} |
| abstained_without_proof | qty | lighting_fixture | 1 | {'CONFLICTING': 1} |
| missed_with_evidence | qty | distribution_board | 1 | {'NOT_FOUND': 1} |
| missed_with_evidence | qty | safety_statutory | 1 | {'NOT_FOUND': 1} |
| missed_with_evidence | remarks | power_cable | 1 | {'NOT_FOUND': 1} |
| unsupported | qty | street_lighting | 1 | {'NEEDS_REVIEW': 1} |

## Candidate

- staged copilot_boq_queries_electrical v1 (inactive; base vNone): `{'categories': [{'category': 'Q1', 'name': 'identity', 'fields': ['*'], 'workers': ['exact', 'semantic'], 'text': '{label} {item} {spec} {identifiers}', 'evidence_types': ['equipment list', 'schedule', 'specification']}, {'category': 'Q2', 'name': 'technical_attributes', 'fields': ['qty', 'scope_of_supply', 'remarks'], 'workers': ['semantic', 'table'], 'text': '{item} {spec} {section_terms} specification rating', 'evidence_types': ['data sheet', 'specification']}, {'category': 'Q3', 'name': 'schedule_quantity', 'fields': ['qty'], 'workers': ['table', 'semantic'], 'text': '{item} {spec} {evidence_types} quantity', 'evidence_types': ['schedule', 'bill of materials']}, {'category': 'Q4', 'name': 'scope_of_supply', 'fields': ['scope_of_supply', 'remarks'], 'workers': ['semantic'], 'text': '{item} scope of supply including accessories hardware exclusions', 'evidence_types': ['scope of work', 'specification']}, {'category': 'Q5', 'name': 'drawing_visual', 'fields': ['qty', 'scope_of_supply'], 'workers': ['visual'], 'text': '{item} {spec} {drawing_terms}', 'evidence_types': ['drawing', 'layout', 'schematic']}, {'category': 'Q6', 'name': 'parent_requirements', 'fields': ['qty', 'scope_of_supply', 'remarks'], 'workers': ['parent'], 'text': '{parent} {section}', 'evidence_types': ['scope of work', 'general specification']}, {'category': 'Q7', 'name': 'cross_reference', 'fields': ['*'], 'workers': ['tag_ref'], 'text': '{identifiers} {label} {item} {spec} drawing schedule reference', 'evidence_types': ['drawing reference', 'schedule reference']}, {'category': 'Q8', 'name': 'commercial_pricing', 'fields': ['unit_rate', 'unit_rate_words', 'total_amount'], 'workers': ['commercial'], 'text': '{item} {spec} unit rate price amount', 'evidence_types': ['price schedule']}, {'category': 'Q9', 'name': 'contingency_notes', 'fields': ['contingency'], 'workers': ['commercial'], 'text': '{item} contingency pricing basis commercial notes', 'evidence_types': ['commercial notes']}, {'category': 'Q10', 'name': 'remarks_unresolved', 'fields': ['remarks'], 'workers': ['semantic'], 'text': '{item} scope of work exclusions clarification', 'evidence_types': ['notes', 'clarifications']}]}`
- given patch

### dev: passed

| metric | baseline | candidate | delta |
|---|---|---|---|
| answerable_accuracy | 0.0 | 0.0 | 0.0 |
| abstention_correctness | 0.9831 | 0.9944 | 0.0113 |
| unsupported_rate | 0.0056 | 0.0056 | 0.0 |
| abstained_without_proof | 0.0112 | 0.0 | -0.0112 |
| attribution_accuracy | None | None | None |
| calculation_accuracy | None | None | None |

### heldout: passed

| metric | baseline | candidate | delta |
|---|---|---|---|
| answerable_accuracy | 0.0 | 0.0 | 0.0 |
| abstention_correctness | 1.0 | 1.0 | 0.0 |
| unsupported_rate | 0.0 | 0.0 | 0.0 |
| abstained_without_proof | 0.0 | 0.0 | 0.0 |
| attribution_accuracy | None | None | None |
| calculation_accuracy | None | None | None |

**Result: passed - promote with `eidos copilot-boq-promote bd92b3b22edd --approve-by NAME`**
