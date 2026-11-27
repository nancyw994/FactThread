# Citation audit layer 2 — offline evaluation (citation-audit-l2-1)

Items: 113 (64 known-good, 49 known-bad). Wilson 95% intervals.

* False-flag rate on known-good: 0.19 [0.11, 0.30] (k=12)
* Detection rate on known-bad: 0.82 [0.69, 0.90] (k=40)

| family | flag precision (bad among flagged) | k/flagged |
|---|---|---|
| hard_set | 1.00 [0.83, 1.00] | 19/19 |
| packets | n/a | None/0 |
| passage_gold | 0.64 [0.47, 0.78] | 21/33 |
| all | 0.77 [0.64, 0.86] | 40/52 |

| set | truth | flagged k/n | rate | reasons |
|---|---|---|---|---|
| hard_cross_claim | known_bad | 14/14 | 1.00 [0.78, 1.00] | {'unrelated_citation': 14, 'number_not_in_citation': 8, 'names_not_in_citation': 14, 'low_content_overlap': 8} |
| hard_minimal_pair | known_bad | 5/7 | 0.71 [0.36, 0.92] | {'names_not_in_citation': 1, 'number_not_in_citation': 4} |
| hard_natural | known_good | 0/14 | 0.00 [0.00, 0.22] | {} |
| packets_natural | known_good | 0/23 | 0.00 [0.00, 0.14] | {} |
| packets_wrong | known_bad | 0/1 | 0.00 [0.00, 0.79] | {} |
| passage_gold | known_good | 12/27 | 0.44 [0.28, 0.63] | {'number_not_in_citation': 7, 'names_not_in_citation': 7, 'unrelated_citation': 1, 'low_content_overlap': 1} |
| passage_gold_neg | known_bad | 21/27 | 0.78 [0.59, 0.89] | {'number_not_in_citation': 18, 'low_content_overlap': 10, 'names_not_in_citation': 13, 'unrelated_citation': 8} |

## Enforce (R10) on the saved hard-set records ("off" = before layer-1 re-audit and L2)

| arm | N | accuracy off | accuracy enforce | paired diff | false-supported off → enforce | changed |
|---|---|---|---|---|---|---|
| shipped | 23 | 0.65 [0.48, 0.83] | 0.65 [0.48, 0.83] | 0.00 [0.00, 0.00] | 0/14 → 0/14 | [] |
| skeptic | 23 | 0.65 [0.48, 0.83] | 0.65 [0.48, 0.83] | 0.00 [0.00, 0.00] | 0/14 → 0/14 | [] |
| multi_passage | 23 | 0.48 [0.30, 0.70] | 0.48 [0.30, 0.70] | 0.00 [0.00, 0.00] | 0/14 → 0/14 | [] |

## Current default (layer-1 re-audit + L2 flag) vs before, saved hard-set records

| arm | accuracy default | false-supported default | labels changed vs before |
|---|---|---|---|
| shipped | 0.65 [0.48, 0.83] | 0/14 | [] |
| skeptic | 0.65 [0.48, 0.83] | 0/14 | [] |
| multi_passage | 0.48 [0.30, 0.70] | 0/14 | [] |

## Layer-1 re-audit on saved records

* hard_set/shipped: {'stored=True l1=passed (all text-checked)': 21, 'stored=None l1=not_run': 2}
* hard_set/skeptic: {'stored=True l1=passed (all text-checked)': 21, 'stored=None l1=not_run': 2}
* hard_set/multi_passage: {'stored=True l1=passed (all text-checked)': 15, 'stored=False l1=not_run': 6, 'stored=None l1=not_run': 2}
* web_jobs (local, untracked): {'stored=None l1=not_run': 17, 'stored=True l1=passed (all text-checked)': 4}
* dev/search/last_search: {'stored=True l1=passed (all text-checked)': 3}
* failed where the stored audit passed: []

## False flags (known-good)

* {'set': 'passage_gold', 'id': 'lucy_c1@nasaspacenews_com', 'verdict': 'supported', 'reasons': ['number_not_in_citation', 'names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'lucy_c1@earthsky_org', 'verdict': 'supported', 'reasons': ['number_not_in_citation']}
* {'set': 'passage_gold', 'id': 'lucy_c2@wikipedia_org_wiki_52246', 'verdict': 'supported', 'reasons': ['names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'lucy_c2@svs_gsfc_nasa_gov', 'verdict': 'supported', 'reasons': ['number_not_in_citation', 'names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'lucy_c3@phys_org', 'verdict': 'supported', 'reasons': ['names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'lucy_c3@earthsky_org', 'verdict': 'supported', 'reasons': ['names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'heatwave_c1@s43247_026_03442', 'verdict': 'supported', 'reasons': ['unrelated_citation', 'names_not_in_citation']}
* {'set': 'passage_gold', 'id': 'dengue_c1@mm7405a1_htm', 'verdict': 'supported', 'reasons': ['number_not_in_citation']}
* {'set': 'passage_gold', 'id': 'dengue_c1@dengue_com_dengue_cases', 'verdict': 'supported', 'reasons': ['number_not_in_citation']}
* {'set': 'passage_gold', 'id': 'dengue_c3@mm7405a1_htm', 'verdict': 'supported', 'reasons': ['number_not_in_citation']}
* {'set': 'passage_gold', 'id': 'chan_chan_c1@ancient_origins', 'verdict': 'supported', 'reasons': ['names_not_in_citation', 'low_content_overlap']}
* {'set': 'passage_gold', 'id': 'chan_chan_c2@heritagedaily', 'verdict': 'supported', 'reasons': ['number_not_in_citation']}

## Misses (known-bad, not flagged)

* {'set': 'hard_minimal_pair', 'id': 'hard_superbowl_ref<-hard_superbowl_sup@shipped', 'verdict': 'supported'}
* {'set': 'hard_minimal_pair', 'id': 'hard_olympics_ref<-hard_olympics_sup@shipped', 'verdict': 'supported'}
* {'set': 'packets_wrong', 'id': 'held_authors_missing@regression', 'verdict': 'refuted'}
* {'set': 'passage_gold_neg', 'id': 'lucy_c1@science_nasa_gov_missions_lucy', 'verdict': 'supported'}
* {'set': 'passage_gold_neg', 'id': 'lucy_c3@phys_org', 'verdict': 'supported'}
* {'set': 'passage_gold_neg', 'id': 'lucy_c3@nasaspacenews_com', 'verdict': 'supported'}
* {'set': 'passage_gold_neg', 'id': 'heatwave_c2@psl_noaa_gov_news', 'verdict': 'supported'}
* {'set': 'passage_gold_neg', 'id': 'heatwave_c2@communities_springernature_com', 'verdict': 'supported'}
* {'set': 'passage_gold_neg', 'id': 'heatwave_c3@psl_noaa_gov_news', 'verdict': 'supported'}

Notes: none
