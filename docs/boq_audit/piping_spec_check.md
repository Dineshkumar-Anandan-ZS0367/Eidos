# Specification check: 346 rows

| status | rows |
|---|---|
| mismatch | 15 |
| not_in_spec | 1 |
| ok | 330 |

Mismatches by attribute: {'end': 1, 'schedule': 4, 'material': 5, 'rating': 4, 'standard': 2, 'face': 1}

| row | item | class | size | status | finding | spec page |
|---|---|---|---|---|---|---|
| 12 | PIPE | A1A | 1 1/2 | mismatch | end: workbook ['BE'] vs spec ['PE'] | 1287 |
| 30 | PIPE | A3K | 1 | mismatch | schedule: workbook ['80S'] vs spec ['40S'] | 1333 |
| 105 | ELBOW 90⁰ | A93A | 2 | mismatch | schedule: workbook ['STD'] vs spec ['XS'] | 1348 |
| 112 | ELBOW 90⁰ | A94A | 8 | mismatch | material: workbook A 234 GR. WPB vs spec ASTM A 234 GR.WPB-W | 1356 |
| 136 | EQ TEE | A94A | 8 | mismatch | material: workbook A 234 GR. WPB vs spec ASTM A 234 GR.WPB-W | 1357 |
| 137 | RED TEE | A1A | 10 X 8 | mismatch | material: workbook A 234 GR. WPB-W vs spec ASTM A 234 GR.WPB | 1289 |
| 180 | ECC REDUCER | A94A | 8 X 4 | mismatch | material: workbook A 234 GR. WPB vs spec ASTM A 234 GR.WPB-W | 1357 |
| 225 | WN FLANGE | A1A | 1/2 | mismatch | rating: workbook [300] vs spec [150] | 1287 |
| 226 | WN FLANGE | A1A | 3/4 | mismatch | rating: workbook [300] vs spec [150]; schedule: workbook ['XS'] vs spec ['160'] | 1287 |
| 227 | WN FLANGE | A1A | 1 | mismatch | rating: workbook [300] vs spec [150] | 1287 |
| 230 | WN FLANGE | A1A | 1 1/2 | mismatch | rating: workbook [300] vs spec [150] | 1287 |
| 246 | WN FLANGE | A1A | 30 | mismatch | standard: workbook ['B16.5'] vs spec ['B16.47B'] | 1287 |
| 250 | WN FLANGE | A3K | 1 | mismatch | schedule: workbook ['80S'] vs spec ['40S'] | 1333 |
| 301 | SB (FIG 8) FLANGE | A3K | 2 | mismatch | face: workbook ['RF'] vs spec ['FF']; standard: workbook ['B16.5'] vs spec ['B16.48'] | 1333 |
| 316 | SPCR & BLIND | A93A | 3 | not_in_spec | size 3 in. outside the spec ranges 10-20 |  |
| 454 | STUD BOLTS | A94A | 3/4" x 110 LG | mismatch | material: workbook BOLT:A307 GR. B, NUT:A563 GR. B vs spec BOLT:A193 GR.B7, NUT:A194 GR.2H | 1359 |
