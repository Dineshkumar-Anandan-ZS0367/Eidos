"""Engineering-domain classification (Piping / Instrumentation / Civil / Electrical, multi-label).

    rules.py       ruleset `domain_rules` interpreter (no vocabulary in code)
    classifier.py  optional small model (<= 9B, provider `classifier_llm`) for units the rules leave open
    stage.py       background stage 97 `domain_classify` (TOC nodes, pages, views, tagged objects, entities)
    lookup.py      effective_domains(): direct labels + labels inherited at query time
    commands.py    `eidos domain-status VID`

Domain labels are a projection: they never change evidence rows or their discipline columns.
"""
