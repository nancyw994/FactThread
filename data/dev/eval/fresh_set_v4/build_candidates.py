#!/usr/bin/env python3
"""Write candidates.json and labelling_sheet.csv for the fresh held-out set (fresh_set_v4).

Drafted 2026-11-28 from public web research (search + fetched pages); NO model API was called and no
page text is stored here, only claim text, source URLs and short notes. ``human_label`` is left empty on
purpose: only Nancy's labels are used by the evaluation. ``drafter_suggestion`` is the drafter's guess, kept
in candidates.json only (NOT in the CSV, so labelling is blind) and never read by any evaluation code.
Protocol: docs/evaluation.md section 3A.9g (committed before this file existed).

Row order and ids are shuffled with a fixed seed so that neighbouring rows / id order do not reveal pairs or labels.

    .venv/bin/python data/dev/eval/fresh_set_v4/build_candidates.py        # refuses to overwrite a filled sheet
"""
from __future__ import annotations

import csv
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_JSON = HERE / "candidates.json"
OUT_CSV = HERE / "labelling_sheet.csv"
S, R, I = "supported", "refuted", "insufficient_evidence"
DRAFTED = "2026-11-28"
SEED = 202611348  # the first seed from 202611301 upward that satisfies the layout rule (twins >= 4 apart, no adjacent same-topic claims); never chosen by labels

RYD = "https://en.wikipedia.org/wiki/2025_Ryder_Cup"
LOU = "https://en.wikipedia.org/wiki/Louvre_robbery"
AVA = "https://en.wikipedia.org/wiki/Avatar:_Fire_and_Ash"
DER = "https://en.wikipedia.org/wiki/2026_Kentucky_Derby"
BBC = "https://www.bbc.com/sport/cricket/articles/c74vmppny9go"
CRICINFO = "https://www.espncricinfo.com/series/the-ashes-2025-26-1455609/australia-vs-england-5th-test-1455615/full-scorecard"
NYC_WIKI = "https://en.wikipedia.org/wiki/2025_New_York_City_mayoral_election"
NYC_NYT = "https://www.nytimes.com/interactive/2025/11/04/us/elections/results-new-york-city-mayor.html"
GRAMMY = "https://www.grammy.com/news/2026-grammys-nominations-full-winners-nominees-list/"
LONDON = "https://worldathletics.org/news/report/sawe-two-hour-assefa-world-record-london-marathon"
PGA = "https://en.wikipedia.org/wiki/2026_PGA_Championship"
ZOOT = "https://thewaltdisneycompany.com/news/zootopia-2-box-office-disney/"
SWIFT = "https://www.billboard.com/music/chart-beat/taylor-swift-life-of-a-showgirl-single-week-sales-record-1236087071/"

T_ASH, T_NYC = "Ashes 2025-26 fifth Test", "2025 New York City mayoral election"
T_GRM, T_LON, T_PGA, T_ZOO = ("68th Grammy Awards, February 2026", "London Marathon, April 2026",
                               "2026 PGA Championship", "Zootopia 2 opening")
T_SWF = "The Life of a Showgirl first week"
T_RYD, T_LOU, T_AVA, T_DER = ("2025 Ryder Cup", "2025 Louvre robbery", "Avatar: Fire and Ash opening", "2026 Kentucky Derby")

# (key, pair, domain, topic, types, claim, label, confidence, why, tricky_note, sheet_note, [sources])
ROWS = [
 ("ash_a", "ash", "sports", T_ASH, ["compound", "attribution", "time_qualified"],
  "Australia won the fifth Ashes Test in Sydney by five wickets on 8 January 2026, chasing 160, to take the 2025-26 series 4-1; Travis Head was player of the match for innings of 163 and 29, and Mitchell Starc was player of the series with 31 wickets.",
  S, "high", "ESPNcricinfo scorecard and BBC: 5 wkts, target 160, 4-1; Head POM (163 & 29); Starc POS (31 wickets).",
  "Two named awards are easy to swap; scores sit in a long scorecard.",
  "Several parts: the result and target, the series score, and the two named awards.", [BBC, CRICINFO]),
 ("ash_b", "ash", "sports", T_ASH, ["compound", "attribution", "time_qualified"],
  "Australia won the fifth Ashes Test in Sydney by five wickets on 8 January 2026, chasing 160, to take the 2025-26 series 4-1; Mitchell Starc was player of the match for innings of 163 and 29, and Travis Head was player of the series with 31 wickets.",
  R, "high", "Edited twin: the two awards are swapped (Head was player of the match, Starc of the series; 163 and 29 are Head's scores).",
  "Edited twin: the two named awards are swapped.",
  "Several parts: the result and target, the series score, and the two named awards.", [BBC, CRICINFO]),
 ("nyc_a", "nyc", "politics", T_NYC, ["compound", "numeric_near_miss", "attribution"],
  "Zohran Mamdani won the 4 November 2025 New York City mayoral election with 1,114,184 votes (50.78%), ahead of Andrew Cuomo with 906,614 votes (41.32%) and Curtis Sliwa with 153,749 votes (7.01%), on the highest turnout for a mayoral race since 1993.",
  S, "high", "Wikipedia and the NYT certified results: 1,114,184 / 906,614 / 153,749; turnout highest since 1993.",
  "Three vote totals and percentages plus a turnout claim; certified figures differ slightly from election-night counts.",
  "Several parts: three candidates' vote totals and shares, and the turnout comparison.", [NYC_WIKI, NYC_NYT]),
 ("nyc_b", "nyc", "politics", T_NYC, ["compound", "numeric_near_miss", "attribution"],
  "Zohran Mamdani won the 4 November 2025 New York City mayoral election with 1,114,184 votes (50.78%), ahead of Andrew Cuomo with 153,749 votes (41.32%) and Curtis Sliwa with 906,614 votes (7.01%), on the highest turnout for a mayoral race since 1993.",
  R, "high", "Edited twin: Cuomo's and Sliwa's vote totals are swapped.",
  "Edited twin: two vote totals are swapped between candidates.",
  "Several parts: three candidates' vote totals and shares, and the turnout comparison.", [NYC_WIKI, NYC_NYT]),
 ("grm_a", "grm", "culture", T_GRM, ["compound", "attribution", "time_qualified"],
  "At the 68th Grammy Awards on 1 February 2026, Bad Bunny became the first artist to win Album of the Year for a Spanish-language album, Kendrick Lamar and SZA won Record of the Year for 'luther', Billie Eilish and Finneas O'Connell won Song of the Year for 'WILDFLOWER', and Olivia Dean won Best New Artist.",
  S, "high", "Grammy.com winners list: AOTY DeBI TiRAR MaS FOToS (first Spanish-language AOTY), Record luther, Song WILDFLOWER, Best New Artist Olivia Dean.",
  "Four categories whose winners are easy to cross-assign; the full list is a very long page.",
  "Several parts: four categories and their winners.", [GRAMMY]),
 ("grm_b", "grm", "culture", T_GRM, ["compound", "attribution", "time_qualified"],
  "At the 68th Grammy Awards on 1 February 2026, Bad Bunny became the first artist to win Album of the Year for a Spanish-language album, Kendrick Lamar and SZA won Song of the Year for 'luther', Billie Eilish and Finneas O'Connell won Record of the Year for 'WILDFLOWER', and Olivia Dean won Best New Artist.",
  R, "high", "Edited twin: Record of the Year and Song of the Year are swapped between 'luther' and 'WILDFLOWER'.",
  "Edited twin: two categories are swapped.",
  "Several parts: four categories and their winners.", [GRAMMY]),
 ("lon_a", "lon", "sports", T_LON, ["compound", "numeric_near_miss", "time_qualified"],
  "Sabastian Sawe won the London Marathon on 26 April 2026 in 1:59:30, the first officially sub-two-hour marathon and 65 seconds inside Kelvin Kiptum's 2023 world record; Yomif Kejelcha was second in 1:59:41 on his marathon debut and Jacob Kiplimo third in 2:00:28.",
  S, "high", "World Athletics report: 1:59:30, 65 s off Kiptum's Chicago 2023 record, Kejelcha 1:59:41 (fastest debut), Kiplimo 2:00:28.",
  "Three times within a minute of each other; the placings are easy to swap.",
  "Several parts: the winning time, the margin over the old record, and the second and third places.", [LONDON]),
 ("lon_b", "lon", "sports", T_LON, ["compound", "numeric_near_miss", "time_qualified"],
  "Sabastian Sawe won the London Marathon on 26 April 2026 in 1:59:30, the first officially sub-two-hour marathon and 65 seconds inside Kelvin Kiptum's 2023 world record; Jacob Kiplimo was second in 1:59:41 on his marathon debut and Yomif Kejelcha third in 2:00:28.",
  R, "high", "Edited twin: the second and third places are swapped (Kejelcha 1:59:41, Kiplimo 2:00:28).",
  "Edited twin: second and third place are swapped.",
  "Several parts: the winning time, the margin over the old record, and the second and third places.", [LONDON]),
 ("pga_a", "pga", "sports", T_PGA, ["compound", "numeric_near_miss", "attribution"],
  "Aaron Rai won the 2026 PGA Championship at Aronimink on 17 May 2026 at 9 under par (271), three strokes ahead of Jon Rahm and Alex Smalley, for his first major title and a winner's share of $3.69 million.",
  S, "high", "Wikipedia: Rai 271 (-9), won by three over runners-up Rahm and Smalley, first major, winner's share $3,690,000.",
  "Score, margin, runners-up and prize in one sentence; the runner-up names are a swap target.",
  "Several parts: the score, the margin, the runners-up and the prize money.", [PGA]),
 ("pga_b", "pga", "sports", T_PGA, ["compound", "numeric_near_miss", "attribution"],
  "Aaron Rai won the 2026 PGA Championship at Aronimink on 17 May 2026 at 9 under par (271), three strokes ahead of Scottie Scheffler and Alex Smalley, for his first major title and a winner's share of $3.69 million.",
  R, "high", "Edited twin: Rahm is replaced by the defending champion Scheffler, who was not a runner-up.",
  "Edited twin: one runner-up name is replaced by a plausible contender.",
  "Several parts: the score, the margin, the runners-up and the prize money.", [PGA]),
 ("zoo_a", "zoo", "culture", T_ZOO, ["compound", "numeric_near_miss", "time_qualified"],
  "Zootopia 2 opened to $559.5 million worldwide over its first five days, $158 million in North America and $401.5 million internationally, the largest global opening ever for an animated film and 239% ahead of the original's opening.",
  S, "high", "Disney release (30 Nov 2025): $559.5M global, $158M domestic, $401.5M international, 239% ahead of the original, largest animated opening.",
  "Three money figures that add up; the domestic/international split is easy to swap.",
  "Several parts: the total, the domestic and international split, and the comparison with the first film.", [ZOOT]),
 ("zoo_b", "zoo", "culture", T_ZOO, ["compound", "numeric_near_miss", "time_qualified"],
  "Zootopia 2 opened to $559.5 million worldwide over its first five days, $401.5 million in North America and $158 million internationally, the largest global opening ever for an animated film and 239% ahead of the original's opening.",
  R, "high", "Edited twin: the domestic and international figures are swapped.",
  "Edited twin: the regional split is swapped.",
  "Several parts: the total, the domestic and international split, and the comparison with the first film.", [ZOOT]),
 # --- stand-alone supported
 ("swf_s", None, "culture", T_SWF, ["compound", "numeric_near_miss", "time_qualified"],
  "Taylor Swift's The Life of a Showgirl, released on 3 October 2025, sold more than 3.4 million copies in its first U.S. week, the biggest album sales week since Luminate began tracking in 1991, passing the 3.378 million of Adele's 25 in 2015.",
  S, "high", "Billboard (10 Oct 2025): more than 3.4 million pure sales, record previously Adele's 25 at 3.378 million; released 3 Oct.",
  "Several figures and dates; the earlier record holder is a swap target.",
  "Several parts: release date, first-week sales, and the earlier record.", [SWIFT]),
 # --- stand-alone refuted (direct contradiction or one-detail edit)
 ("swf_r", None, "culture", T_SWF, ["compound", "numeric_near_miss", "attribution"],
  "Taylor Swift's The Life of a Showgirl, released on 3 October 2025, sold more than 3.4 million copies in its first U.S. week, the biggest album sales week since Luminate began tracking in 1991, passing the 2.416 million of *NSYNC's No Strings Attached in 2000.",
  R, "high", "Billboard: the record it passed was Adele's 25 at 3.378 million; 2.416 million is *NSYNC's 2000 week, a lower figure, not the previous record.",
  "One-detail edit: the previous record holder and figure are replaced by an older, lower one.",
  "Several parts: release date, first-week sales, and the earlier record.", [SWIFT]),
 # --- insufficient evidence: private deliberations, internal targets, unrecorded details
 ("ash_i", None, "sports", T_ASH, ["unverifiable_internal"],
  "England's selectors privately discussed dropping Joe Root before the fifth Ashes Test in Sydney.",
  I, "high", "The scorecard is public (Root scored 160); a private selection discussion is not.",
  "The scorecard is documented; the private discussion is not.", "The match is documented; check whether this discussion was published.", [BBC]),
 ("nyc_i", None, "politics", T_NYC, ["unverifiable_internal"],
  "Andrew Cuomo's campaign advisers privately urged him to concede before the polls closed on 4 November 2025.",
  I, "high", "The results are public; private advice to a candidate is not.",
  "The results are documented; the private advice is not.", "The result is documented; check whether this advice was published.", [NYC_WIKI]),
 ("nyc_i2", None, "politics", T_NYC, ["unverifiable_internal", "unverifiable_quantity"],
  "Zohran Mamdani's campaign polling in the final week of the race showed him leading Cuomo by more than 15 points.",
  I, "high", "The final result (50.78% to 41.32%) is public; the campaign's internal polling is not.",
  "The result is documented; the internal polling is not.", "The result is documented; check whether this polling was published.", [NYC_WIKI]),
 ("grm_i", None, "culture", T_GRM, ["unverifiable_internal", "unverifiable_quantity"],
  "Recording Academy voters were split roughly 55 to 45 between Bad Bunny and Kendrick Lamar in the final Album of the Year tally.",
  I, "high", "The winner is public; the vote tally is confidential.",
  "The winner is documented; the vote tally is not.", "The winner is documented; check whether a tally was published.", [GRAMMY]),
 ("lon_i", None, "sports", T_LON, ["unverifiable_internal"],
  "Sabastian Sawe's coaching team agreed in advance that he would make his decisive move with one mile remaining.",
  I, "high", "The race report is public (he moved with a mile to go); the team's advance plan is not.",
  "The race is documented; the advance plan is not.", "The race is documented; check whether this plan was published.", [LONDON]),
 ("pga_i", None, "sports", T_PGA, ["unverifiable_internal"],
  "Aaron Rai's caddie advised him to lay up on the par-5 16th hole in the final round of the 2026 PGA Championship.",
  I, "high", "The result and scores are public; a caddie's private advice is not.",
  "The result is documented; the private advice is not.", "The result is documented; check whether this advice was published.", [PGA]),
 ("zoo_i", None, "culture", T_ZOO, ["unverifiable_internal", "unverifiable_quantity"],
  "Disney executives privately forecast an opening of about $400 million worldwide for Zootopia 2 before its release.",
  I, "high", "The opening gross is public; an internal forecast is not.",
  "The gross is documented; the internal forecast is not.", "The gross is documented; check whether this forecast was published.", [ZOOT]),
 ("swf_i", None, "culture", T_SWF, ["unverifiable_internal"],
  "Taylor Swift personally approved the $4.99 price of the four iTunes Store-exclusive editions of The Life of a Showgirl.",
  I, "high", "The editions and their price are public; who approved the price is not.",
  "The price is documented; the approval is not.", "The price is documented; check whether this approval was published.", [SWIFT]),
 # --- new topics (the hard set already uses Artemis II, Super Bowl LX, Milan Cortina, the October 2026 FOMC and the Nobel Prize, so those were dropped)
 ("ryd_a", "ryd", "sports", T_RYD, ["compound", "numeric_near_miss", "attribution"],
  "Europe beat the United States 15-13 in the 2025 Ryder Cup at Bethpage Black, led 11-1/2 to 4-1/2 after Saturday's matches, and retained the cup on Sunday when Shane Lowry birdied the 18th hole to halve his singles match with Russell Henley.",
  S, "high", "Wikipedia: 15-13; 11 1/2-4 1/2 lead after Saturday; Europe retained the cup when Lowry birdied 18 to halve with Henley (14-11).",
  "Final score, an intermediate score and a named player in a different paragraph each.",
  "Several parts: the final score, the Saturday-night lead, and who clinched the cup.", [RYD]),
 ("ryd_b", "ryd", "sports", T_RYD, ["compound", "numeric_near_miss", "attribution"],
  "Europe beat the United States 15-13 in the 2025 Ryder Cup at Bethpage Black, led 10-1/2 to 5-1/2 after Saturday's matches, and retained the cup on Sunday when Shane Lowry birdied the 18th hole to halve his singles match with Russell Henley.",
  R, "high", "Edited twin: the Saturday-night lead was 11 1/2-4 1/2, not 10 1/2-5 1/2.",
  "Edited twin: the intermediate score is changed.",
  "Several parts: the final score, the Saturday-night lead, and who clinched the cup.", [RYD]),
 ("lou_a", "lou", "culture", T_LOU, ["compound", "numeric_near_miss", "time_qualified"],
  "On 19 October 2025 thieves disguised as construction workers stole eight pieces of the French Crown Jewels, valued at about 88 million euros, from the Galerie d'Apollon of the Louvre; the robbery took less than eight minutes, of which the thieves spent four inside the museum, using a furniture lift to reach a window.",
  S, "high", "Wikipedia: 19 Oct 2025, eight pieces, about 88 million euros, under eight minutes, four in the museum, furniture lift.",
  "Four numbers (date, count, value, minutes) in one sentence; the minutes figures are a swap target.",
  "Several parts: the date, the number of pieces, the value, and the timings.", [LOU]),
 ("lou_b", "lou", "culture", T_LOU, ["compound", "numeric_near_miss", "time_qualified"],
  "On 19 October 2025 thieves disguised as construction workers stole eight pieces of the French Crown Jewels, valued at about 88 million euros, from the Galerie d'Apollon of the Louvre; the robbery took less than eight minutes, of which the thieves spent seven inside the museum, using a furniture lift to reach a window.",
  R, "high", "Edited twin: the thieves spent four minutes inside, not seven.",
  "Edited twin: one time figure is changed.",
  "Several parts: the date, the number of pieces, the value, and the timings.", [LOU]),
 ("ava_a", "ava", "culture", T_AVA, ["compound", "numeric_near_miss", "time_qualified"],
  "Avatar: Fire and Ash opened in the United States on 19 December 2025 with $89.2 million in the United States and Canada and $347.1 million worldwide, topping the $77 million domestic debut of the first Avatar; its Thursday previews made $12 million, $5 million less than those of The Way of Water.",
  S, "high", "Wikipedia: $347.1M worldwide, $89.2M domestic, 2009 film's $77M debut, previews $12M, $5M less than The Way of Water.",
  "Money figures and a comparison that can be flipped.",
  "Several parts: the release date, domestic and worldwide openings, and two comparisons.", [AVA]),
 ("ava_b", "ava", "culture", T_AVA, ["compound", "numeric_near_miss", "time_qualified"],
  "Avatar: Fire and Ash opened in the United States on 19 December 2025 with $89.2 million in the United States and Canada and $347.1 million worldwide, topping the $77 million domestic debut of the first Avatar; its Thursday previews made $12 million, $5 million more than those of The Way of Water.",
  R, "high", "Edited twin: the previews were $5 million less than The Way of Water's, not more.",
  "Edited twin: the direction of one comparison is flipped.",
  "Several parts: the release date, domestic and worldwide openings, and two comparisons.", [AVA]),
 ("der_a", "der", "sports", T_DER, ["compound", "numeric_near_miss", "attribution"],
  "Golden Tempo won the 152nd Kentucky Derby on 2 May 2026 at Churchill Downs in 2:02.27, by a neck over Renegade, giving trainer Cherie DeVaux the first Derby win by a woman trainer; the winning jockey Jose Ortiz beat his brother Irad Ortiz Jr., who rode Renegade.",
  S, "high", "Wikipedia: Golden Tempo, 2:02.27, neck over Renegade, first woman trainer to win, Jose Ortiz beat brother Irad on Renegade.",
  "Time, margin, firsts and two brothers whose roles are easy to swap.",
  "Several parts: the time and margin, the trainer's first, and which brother rode the winner.", [DER]),
 ("der_b", "der", "sports", T_DER, ["compound", "numeric_near_miss", "attribution"],
  "Golden Tempo won the 152nd Kentucky Derby on 2 May 2026 at Churchill Downs in 2:02.27, by a neck over Renegade, giving trainer Cherie DeVaux the first Derby win by a woman trainer; the winning jockey Irad Ortiz Jr. beat his brother Jose Ortiz, who rode Renegade.",
  R, "high", "Edited twin: the brothers' mounts are swapped (Jose rode Golden Tempo, Irad rode Renegade).",
  "Edited twin: the two brothers' roles are swapped.",
  "Several parts: the time and margin, the trainer's first, and which brother rode the winner.", [DER]),
 # --- stand-alone supported (new)
 ("ash_s", None, "sports", T_ASH, ["compound", "numeric_near_miss"],
  "In the 2025-26 Ashes, Australia won the first two Tests by eight wickets each and the third Test by 82 runs, while England won the fourth Test in Melbourne by four wickets.",
  S, "high", "BBC and ESPNcricinfo series results.",
  "Four results in one sentence; the margins are easy to mix up.",
  "Several parts: the margin in each of four Tests.", [BBC]),
 ("pga_s", None, "sports", T_PGA, ["compound", "time_qualified"],
  "Aaron Rai became the first English winner of the PGA Championship since Jim Barnes in 1919, in a field of 156 players where the cut fell at 4 over par.",
  S, "high", "Wikipedia: first English PGA winner since Jim Barnes (1919); field of 156; cut at +4 (144).",
  "A historical comparison and two field facts.",
  "Several parts: the historical first, the field size, and the cut line.", [PGA]),
 # --- stand-alone refuted (new)
 ("ryd_r", None, "sports", T_RYD, ["compound", "time_qualified"],
  "Europe's 15-13 win at Bethpage Black in September 2025 made them the first away team to win the Ryder Cup since 2002.",
  R, "high", "Wikipedia: the first away win since 2012, not 2002.",
  "One-detail edit: the year of the previous away win is changed.",
  "Two parts: the score and the 'first away win since' claim.", [RYD]),
 ("lou_r", None, "culture", T_LOU, ["compound", "time_qualified", "attribution"],
  "Two suspects in the Louvre robbery were arrested on 25 October 2025, one of them at Charles de Gaulle Airport while trying to board a plane bound for Morocco.",
  R, "high", "Wikipedia: the plane was bound for Algeria, not Morocco.",
  "One-detail edit: the destination country is changed.",
  "Several parts: the date, the number arrested and the destination.", [LOU]),
 # --- insufficient evidence (new)
 ("ryd_i", None, "sports", T_RYD, ["unverifiable_internal"],
  "Luke Donald and his vice captains settled the order of Europe's Sunday singles lineup in a Saturday-night meeting that lasted more than two hours.",
  I, "high", "The lineup and results are public; the length of a private captains' meeting is not.",
  "The lineup is documented; the private meeting is not.", "The result is documented; check whether this meeting was published.", [RYD]),
 ("ryd_i2", None, "sports", T_RYD, ["unverifiable_internal"],
  "Keegan Bradley privately considered leaving Scottie Scheffler out of the Saturday afternoon fourballs.",
  I, "high", "The pairings are public; what the captain privately considered is not.",
  "The pairings are documented; the private deliberation is not.", "The pairings are documented; check whether this deliberation was published.", [RYD]),
 ("lou_i", None, "culture", T_LOU, ["unverifiable_internal", "unverifiable_quantity"],
  "The four thieves who carried out the Louvre robbery were paid a total of 5 million euros by the person who commissioned it.",
  I, "high", "The robbery is documented; payments among the crew are not published.",
  "The robbery is documented; the payments are not.", "The robbery is documented; check whether any payment was published.", [LOU]),
 ("lou_i2", None, "culture", T_LOU, ["unverifiable_internal"],
  "The thieves rehearsed the break-in using a furniture lift at a site outside Paris during the week before 19 October 2025.",
  I, "high", "The robbery is documented; the crew's preparations are not published.",
  "The robbery is documented; the rehearsal is not.", "The robbery is documented; check whether a rehearsal was published.", [LOU]),
 ("ava_i", None, "culture", T_AVA, ["unverifiable_internal"],
  "James Cameron personally rejected a 190-minute cut of Avatar: Fire and Ash and insisted on the 197-minute running time.",
  I, "high", "The running time (197 minutes) is public; who rejected which cut is not.",
  "The running time is documented; the private decision is not.", "The running time is documented; check whether this decision was published.", [AVA]),
 ("der_i", None, "sports", T_DER, ["unverifiable_internal"],
  "Cherie DeVaux and Jose Ortiz agreed in a private meeting on the morning of the Derby to hold Golden Tempo near the back of the field early on.",
  I, "high", "The race is documented; a private riding plan is not.",
  "The race is documented; the private plan is not.", "The race is documented; check whether this plan was published.", [DER]),
]


def build() -> tuple[dict, list[dict]]:
    order = list(range(len(ROWS)))
    random.Random(SEED).shuffle(order)
    cases = []
    for new_no, idx in enumerate(order, start=1):
        key, pair, domain, topic, types, claim, label, conf, why, tricky, sheet_note, sources = ROWS[idx]
        cases.append({
            "id": f"fs{new_no:02d}", "claim": claim, "domain": domain, "topic": topic, "types": types,
            "pair": pair, "suggested_sources": [{"url": u} for u in sources],
            "tricky_note": tricky, "sheet_note": sheet_note,
            "drafter_suggestion": {"label": label, "confidence": conf, "basis": why},
            "human_label": None, "human_basis": None,
        })
    doc = {
        "version": "fresh-set-v4", "status": "candidates; unlabelled until Nancy fills labelling_sheet.csv",
        "role": "held-out confirmation set: never tune prompts, retrieval or thresholds on it; run each pre-registered system once",
        "drafted_on": DRAFTED, "drafted_by": "Grok Bot, from public web research; no model API was called",
        "label_values": [S, R, I],
        "note": ("Only human_label (from Nancy) is ever used as the gold label. drafter_suggestion is the drafter's guess and is "
                 "ignored by every loader; it is not in the CSV. Page text is third-party and is not stored; sources are URLs only. "
                 "Refuted claims are minimal edits of a supported twin (same `pair`) or of a stand-alone supported claim. "
                 "insufficient_evidence claims concern private decisions, internal numbers or unrecorded details. "
                 "Topics do not overlap the 23-claim hard set, fresh_set_v1, fresh_set_v2, fresh_set_v3, or the dev fixtures. "
                 "Protocol: docs/evaluation.md section 3A.9g."),
        "cases": cases,
    }
    return doc, cases


def write_csv(cases: list[dict], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:  # BOM so Excel reads UTF-8
        w = csv.writer(handle)
        w.writerow(["id", "claim", "suggested_sources", "notes", "human_label", "human_basis"])
        for c in cases:
            w.writerow([c["id"], c["claim"], "\n".join(s["url"] for s in c["suggested_sources"]), c["sheet_note"], "", ""])


def main() -> int:
    if OUT_CSV.exists():
        with OUT_CSV.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        if any((r.get("human_label") or "").strip() for r in rows):
            print("labelling_sheet.csv already has labels; refusing to overwrite", file=sys.stderr)
            return 1
    doc, cases = build()
    OUT_JSON.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_csv(cases, OUT_CSV)
    print(f"wrote {OUT_JSON.name} ({len(cases)} claims) and {OUT_CSV.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
