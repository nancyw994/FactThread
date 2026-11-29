| bucket | v2 | v3 | combined |
|---|---|---|---|
| search | 2 | 1 | 3 |
| fetch | 1 | 0 | 1 |
| passage | 21 | 20 | 41 |
| citation | 1 | 1 | 2 |
| judge | 1 | 1 | 2 |
| ambiguity | 1 | 1 | 2 |
| total | 27 | 24 | 51 |

Sub-types: ambiguity/drafter_vs_human_label 2; citation/validation_failed 2; fetch/relevant_source_unreadable 1; judge/decisive_on_ie_label 1; judge/ie_despite_adequate_passages 1; passage/ie_label_no_passage 12; passage/no_passage_selected 13; passage/passages_miss_content_words 2; passage/passages_miss_key_terms 2; passage/passages_miss_numbers 12; search/fetched_page_lacks_claim_fact 1; search/fetched_pages_lack_claim_fact 1; search/fetched_pages_lack_claim_figure 1
- v2: 27 of 40 claims wrong or without a verdict
- v3: 24 of 40 claims wrong or without a verdict

First pass (strict=False, no number rules): {"search": 3, "fetch": 1, "passage": 29, "citation": 3, "judge": 13, "ambiguity": 2, "total": 51}
