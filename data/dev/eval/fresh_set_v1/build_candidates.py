#!/usr/bin/env python3
"""Write candidates.json and labelling_sheet.csv for the fresh held-out set (fresh_set_v1).

Drafted 2026-11-28 from public web research (search + fetched pages); NO model API was called and no
page text is stored here, only claim text, source URLs and short notes. ``human_label`` is left empty on
purpose: only Nancy's labels are used by the evaluation. ``drafter_suggestion`` is the drafter's guess, kept
in candidates.json only (NOT in the CSV, so labelling is blind) and never read by any evaluation code.

Row order and ids are shuffled with a fixed seed so that neighbouring rows / id order do not reveal pairs or labels.

    .venv/bin/python data/dev/eval/fresh_set_v1/build_candidates.py        # refuses to overwrite a filled sheet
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

# (key, pair, domain, topic, types, claim, suggestion, confidence, why, tricky_note, sheet_note, [sources])
ROWS = [
 ("switch_price_a", "switch_price", "tech", "Nintendo Switch 2 US launch price", ["numeric_near_miss", "time_qualified"],
  "Nintendo Switch 2 launched in the United States on June 5, 2025, with a suggested retail price of $449.99 for the console alone.",
  S, "high", "Nintendo's launch-day and pricing pages give $449.99 for the system and $499.99 for the Mario Kart World bundle.",
  "The bundle price ($499.99) is a near-miss distractor; price is for the console alone.",
  "Check the price of the console alone, not a bundle.",
  ["https://www.nintendo.com/us/whatsnew/power-up-your-play-with-nintendo-switch-2-and-mario-kart-world-launching-today/",
   "https://www.nintendo.com/us/whatsnew/nintendo-maintains-nintendo-switch-2-pricing-retail-pre-orders-to-begin-april-24-in-u-s/"]),
 ("switch_price_b", "switch_price", "tech", "Nintendo Switch 2 US launch price", ["numeric_near_miss", "time_qualified"],
  "Nintendo Switch 2 launched in the United States on June 5, 2025, with a suggested retail price of $499.99 for the console alone.",
  R, "high", "$499.99 is the Mario Kart World bundle price; the console alone was $449.99.",
  "Edited twin of the $449.99 claim; the swapped figure is a real nearby price.",
  "Check the price of the console alone, not a bundle.",
  ["https://www.nintendo.com/us/whatsnew/power-up-your-play-with-nintendo-switch-2-and-mario-kart-world-launching-today/",
   "https://www.nintendo.com/us/whatsnew/nintendo-switch-2-sets-record-selling-over-3-5-million-units-globally-in-first-four-days/"]),
 ("ws_a", "ws", "sports", "2025 World Series Game 7 and MVP", ["compound", "attribution"],
  "Yoshinobu Yamamoto was named MVP of the 2025 World Series after the Los Angeles Dodgers beat the Toronto Blue Jays 5-4 in 11 innings in Game 7.",
  S, "high", "AP and MLB.com: Dodgers 5-4 in 11 innings; Yamamoto World Series MVP.",
  "Compound (MVP + score + innings). Ohtani and Will Smith are more famous for the night, so attribution is a distractor.",
  "Two parts: who was MVP and the score/innings.",
  ["https://www.mlb.com/news/yoshinobu-yamamoto-wins-2025-world-series-mvp",
   "https://apnews.com/article/world-series-dodgers-blue-jays-score-a9daf1f7ebdd75d5e7bf85d5e7ba22b9"]),
 ("ws_b", "ws", "sports", "2025 World Series Game 7 and MVP", ["compound", "attribution"],
  "Shohei Ohtani was named MVP of the 2025 World Series after the Los Angeles Dodgers beat the Toronto Blue Jays 5-4 in 11 innings in Game 7.",
  R, "high", "The MVP was Yoshinobu Yamamoto; the rest of the claim (score, innings) is correct.",
  "Edited twin: one wrong person inside an otherwise true compound claim; Ohtani is a plausible-sounding star.",
  "Two parts: who was MVP and the score/innings.",
  ["https://www.mlb.com/news/yoshinobu-yamamoto-wins-2025-world-series-mvp",
   "https://apnews.com/article/yoshinobu-yamamoto-dodgers-mvp-5c86d71ebfd8544a75a6bc526df9b8c9"]),
 ("nba_a", "nba", "sports", "2026 NBA Finals", ["compound", "numeric_near_miss"],
  "The New York Knicks beat the San Antonio Spurs 4-1 in the 2026 NBA Finals, with Jalen Brunson scoring 45 points in the clinching Game 5.",
  S, "high", "Basketball-Reference, NBA.com, CBS Sports: Knicks 4-1; Brunson 45 in Game 5 (94-90).",
  "Compound series result + one player figure.",
  "Two parts: the series result and one player's points in one game.",
  ["https://www.basketball-reference.com/playoffs/2026-nba-finals-knicks-vs-spurs.html",
   "https://www.cbssports.com/nba/news/knicks-spurs-score-live-updates-nba-finals-game-5/live/"]),
 ("nba_b", "nba", "sports", "2026 NBA Finals", ["compound", "numeric_near_miss"],
  "The New York Knicks beat the San Antonio Spurs 4-1 in the 2026 NBA Finals, with Jalen Brunson scoring 50 points in the clinching Game 5.",
  R, "high", "Brunson scored 45, not 50; 50-point closeouts are only Giannis Antetokounmpo and Bob Pettit per CBS Sports.",
  "Edited twin: a plausible round number; the true figure is a Knicks Finals record, so 50 sounds natural.",
  "Two parts: the series result and one player's points in one game.",
  ["https://www.cbssports.com/nba/news/knicks-spurs-score-live-updates-nba-finals-game-5/live/",
   "https://en.wikipedia.org/wiki/2026_NBA_Finals"]),
 ("win10_a", "win10", "tech", "Windows 10 consumer Extended Security Updates", ["time_qualified"],
  "Microsoft's consumer Windows 10 Extended Security Updates program provides security updates through October 12, 2027.",
  S, "medium", "Microsoft's ESU page (retrieved 2026-11-28) says enrolment and coverage run to October 12, 2027; BleepingComputer reports the June 2026 one-year extension.",
  "Time-qualified: the end date was extended in June 2026; older pages and articles give the earlier end date.",
  "The answer depends on the date; use the most recent official page.",
  ["https://www.microsoft.com/en-us/windows/extended-security-updates",
   "https://www.bleepingcomputer.com/news/microsoft/microsoft-quietly-extends-free-windows-10-esu-support-to-october-2027/"]),
 ("win10_b", "win10", "tech", "Windows 10 consumer Extended Security Updates", ["time_qualified"],
  "Microsoft's consumer Windows 10 Extended Security Updates program provides security updates only through October 2026.",
  R, "medium", "This was the original end date; Microsoft extended it to October 12, 2027 in June 2026 (outdated rather than never true).",
  "Outdated-but-once-true. Nancy decides whether 'refuted' is the right label for a superseded date; note it in human_basis.",
  "The answer depends on the date; use the most recent official page.",
  ["https://www.microsoft.com/en-us/windows/extended-security-updates",
   "https://www.bleepingcomputer.com/news/microsoft/microsoft-quietly-extends-free-windows-10-esu-support-to-october-2027/"]),
 ("shutdown_a", "shutdown", "policy", "2025 US federal government shutdown", ["compound", "numeric_near_miss"],
  "The 2025 U.S. federal government shutdown lasted 43 days, ending when President Trump signed a funding bill on November 12, 2025 after the House passed it 222-209.",
  S, "high", "AP, ABC, Reuters: 43 days (Oct 1-Nov 12), House vote 222-209, signed Nov 12.",
  "Compound: duration + date + vote count.",
  "Three details: length, signing date, House vote.",
  ["https://apnews.com/article/government-shutdown-reopen-update-house-returns-5771f2befb15f4ab45e327369f2e98d9",
   "https://abcnews.com/Politics/house-set-vote-ending-government-shutdown/story?id=127421219"]),
 ("shutdown_b", "shutdown", "policy", "2025 US federal government shutdown", ["compound", "numeric_near_miss"],
  "The 2025 U.S. federal government shutdown lasted 35 days, ending when President Trump signed a funding bill on November 12, 2025 after the House passed it 222-209.",
  R, "high", "It lasted 43 days; 35 days was the previous record (2018-19 shutdown).",
  "Edited twin: the swapped number is the previous record, a natural confusion.",
  "Three details: length, signing date, House vote.",
  ["https://en.wikipedia.org/wiki/2025_United_States_federal_government_shutdown",
   "https://www.reuters.com/legal/government/us-house-vote-deal-end-longest-government-shutdown-history-2025-11-12/"]),
 ("hiv_a", "hiv", "science", "FDA approval of lenacapavir (Yeztugo) for HIV PrEP", ["compound", "numeric_near_miss"],
  "The FDA approved Gilead's lenacapavir (Yeztugo) on June 18, 2025 for HIV pre-exposure prophylaxis, given by injection once every six months.",
  S, "high", "Gilead release of June 18, 2025 and the FDA label: twice-yearly injection for PrEP.",
  "Compound: date + indication + dosing interval; other long-acting PrEP (cabotegravir) uses a different interval.",
  "Check the date, the use, and the dosing interval.",
  ["https://www.gilead.com/news/news-details/2025/yeztugo-lenacapavir-is-now-the-first-and-only-fda-approved-hiv-prevention-option-offering-6-months-of-protection",
   "https://www.accessdata.fda.gov/drugsatfda_docs/label/2025/220020s000lbl.pdf"]),
 ("hiv_b", "hiv", "science", "FDA approval of lenacapavir (Yeztugo) for HIV PrEP", ["compound", "numeric_near_miss"],
  "The FDA approved Gilead's lenacapavir (Yeztugo) on June 18, 2025 for HIV pre-exposure prophylaxis, given by injection once every two months.",
  R, "high", "Yeztugo is given every six months; every-two-months is the interval of a different injectable PrEP (cabotegravir).",
  "Edited twin: the wrong interval belongs to another real drug.",
  "Check the date, the use, and the dosing interval.",
  ["https://www.gilead.com/news/news-details/2025/yeztugo-lenacapavir-is-now-the-first-and-only-fda-approved-hiv-prevention-option-offering-6-months-of-protection",
   "https://www.cdc.gov/mmwr/volumes/74/wr/mm7435a1.htm"]),
 ("scotus_a", "scotus", "policy", "Supreme Court IEEPA tariffs decision", ["compound", "attribution"],
  "In Learning Resources v. Trump, decided February 20, 2026, the Supreme Court ruled 6-3 that IEEPA does not authorize the President to impose tariffs, with Chief Justice Roberts writing the majority opinion.",
  S, "high", "SCOTUSblog and the Court's docket: 6-3, opinion by Roberts, Feb 20, 2026.",
  "Compound with an authorship attribution; the opinion was fractured (partial plurality parts, many concurrences).",
  "Three details: date, vote, and who wrote the majority opinion.",
  ["https://www.scotusblog.com/cases/learning-resources-inc-v-trump/",
   "https://www.supremecourt.gov/opinions/25pdf/24-1287_4gcj.pdf"]),
 ("scotus_b", "scotus", "policy", "Supreme Court IEEPA tariffs decision", ["compound", "attribution"],
  "In Learning Resources v. Trump, decided February 20, 2026, the Supreme Court ruled 6-3 that IEEPA does not authorize the President to impose tariffs, with Justice Kavanaugh writing the majority opinion.",
  R, "high", "Roberts wrote for the Court; Kavanaugh wrote the principal dissent (joined by Thomas and Alito).",
  "Edited twin: the named justice is a real participant on the other side.",
  "Three details: date, vote, and who wrote the majority opinion.",
  ["https://www.scotusblog.com/cases/learning-resources-inc-v-trump/",
   "https://www.reuters.com/legal/government/us-supreme-court-rejects-trumps-global-tariffs-2026-02-20/"]),
 ("wimb_a", "wimb", "sports", "2026 Wimbledon men's final", ["attribution", "numeric_near_miss"],
  "Jannik Sinner defended his Wimbledon title in 2026 by beating Alexander Zverev in four sets in the men's singles final.",
  S, "high", "ATP Tour: 6-7(7), 7-6(2), 6-3, 6-4 on July 12, 2026; Sinner became the 10th man to defend the title.",
  "Set count is the detail; the scoreline starts with a lost set so 'straight sets' is a tempting error.",
  "Check who won and in how many sets.",
  ["https://www.atptour.com/en/news/sinner-zverev-wimbledon-2026-final-sunday",
   "https://en.wikipedia.org/wiki/2026_Wimbledon_Championships_%E2%80%93_Men%27s_singles"]),
 ("wimb_b", "wimb", "sports", "2026 Wimbledon men's final", ["attribution", "numeric_near_miss"],
  "Jannik Sinner defended his Wimbledon title in 2026 by beating Alexander Zverev in straight sets in the men's singles final.",
  R, "high", "Zverev won the first set (7-6) so it was not straight sets; Sinner won in four.",
  "Edited twin: right players and winner, wrong set count.",
  "Check who won and in how many sets.",
  ["https://www.atptour.com/en/news/sinner-zverev-wimbledon-2026-final-sunday",
   "https://www.bbc.co.uk/sport/tennis/live/c747z03p2zpt"]),
 ("gold_a", "gold", "economics", "Gold above $4,000 per ounce", ["time_qualified"],
  "Gold first traded above $4,000 per ounce in October 2025.",
  S, "high", "Reuters, CNBC, BBC: first break above $4,000 on Oct 7-8, 2025 (date differs by time zone).",
  "The day differs by source (CNBC Oct 7 US time, Reuters/Bloomberg Oct 8); the month does not. Kept month-level on purpose.",
  "Only the month is claimed; sources may differ by a day.",
  ["https://www.cnbc.com/2025/10/07/gold-4000-record.html",
   "https://www.reuters.com/world/india/gold-vaults-over-4000-rush-safety-fed-easing-bets-2025-10-08/"]),
 ("gold_b", "gold", "economics", "Gold above $4,000 per ounce", ["time_qualified"],
  "Gold first traded above $4,000 per ounce in September 2025.",
  R, "high", "The first break above $4,000 was in October 2025; gold was below that through September.",
  "Edited twin: a one-month shift.",
  "Only the month is claimed; sources may differ by a day.",
  ["https://www.cnbc.com/2025/10/07/gold-4000-record.html",
   "https://www.bbc.com/news/articles/c8ex3wgjlexo"]),
 ("atlas_a", "atlas", "science", "Interstellar comet 3I/ATLAS", ["time_qualified", "numeric_near_miss", "compound"],
  "NASA says the interstellar comet 3I/ATLAS was reported to the Minor Planet Center on July 1, 2025, and made its closest approach to the Sun on October 30, 2025, at about 1.4 astronomical units.",
  S, "medium", "NASA's 3I/ATLAS facts page gives July 1 discovery report and perihelion on Oct. 30, 2025 at about 1.4 AU.",
  "Some sources (e.g. Wikipedia) give perihelion as Oct 29 (UTC vs date used by NASA); the claim attributes the Oct 30 date to NASA.",
  "Dates and distance are attributed to NASA; other sources may differ by a day.",
  ["https://science.nasa.gov/solar-system/comets/3i-atlas/3i-atlas-facts-and-faqs/",
   "https://en.wikipedia.org/wiki/3I/ATLAS"]),
 ("atlas_b", "atlas", "science", "Interstellar comet 3I/ATLAS", ["time_qualified", "numeric_near_miss", "compound"],
  "NASA says the interstellar comet 3I/ATLAS was reported to the Minor Planet Center on July 1, 2025, and made its closest approach to the Sun on October 30, 2025, at about 0.4 astronomical units.",
  R, "high", "NASA gives about 1.4 AU (just outside Mars's orbit), not 0.4 AU.",
  "Edited twin: one digit changed; 0.4 AU would be inside Mercury's orbit.",
  "Dates and distance are attributed to NASA; other sources may differ by a day.",
  ["https://science.nasa.gov/solar-system/comets/3i-atlas/3i-atlas-facts-and-faqs/",
   "https://minorplanetcenter.net/db_search/show_object?object_id=3I"]),
 # ---- standalone supported
 ("ballon", None, "sports", "2025 men's Ballon d'Or voting", ["compound", "numeric_near_miss", "attribution"],
  "Ousmane Dembélé won the 2025 men's Ballon d'Or with 1,380 points, ahead of runner-up Lamine Yamal with 1,059.",
  S, "high", "UEFA.com official voting results: Dembélé 1380, Yamal 1059.",
  "Compound with two exact point totals and a rank order.",
  "Check the winner, the runner-up and both point totals.",
  ["https://www.uefa.com/uefachampionsleague/news/029e-1eeae3a29e5c-64e217276491-1000--2025-ballon-d-or-voting-results-official-rankings/",
   "https://www.bbc.com/sport/football/articles/c9v71gxp02ro"]),
 ("btc", None, "economics", "Bitcoin all-time high", ["time_qualified", "numeric_near_miss"],
  "As of November 2026, Bitcoin's all-time high price is about $126,000, set on October 6, 2025.",
  S, "medium", "Reuters (Oct 6, 2025) and price trackers show a peak of ~$126,198; later coverage says the price has stayed below it.",
  "'As of' claim: it would be false if a newer high had been set; exchange-to-exchange prices differ by a few hundred dollars.",
  "The claim is 'as of November 2026'; exchanges differ slightly.",
  ["https://www.reuters.com/business/bitcoin-hovers-near-all-time-high-2025-10-06/",
   "https://bitcoinalltimehigh.com/"]),
 ("aus", None, "policy", "Australia social media minimum age", ["compound", "numeric_near_miss", "time_qualified"],
  "Australia's social media minimum age rules took effect on 10 December 2025, with penalties of up to A$49.5 million for platforms that fail to take reasonable steps to keep under-16s off their services.",
  S, "high", "eSafety Commissioner release of 10 Dec 2025: enforcement from that day, penalties of up to $49.5 million.",
  "Compound: date + maximum penalty; the law sets obligations on platforms, not on children or parents.",
  "Three details: start date, who is penalised, and the maximum amount.",
  ["https://www.esafety.gov.au/newsroom/media-releases/australia-makes-history-with-the-social-media-minimum-age",
   "https://www.reuters.com/legal/litigation/australia-social-media-ban-takes-effect-world-first-2025-12-09/"]),
 # ---- standalone refuted
 ("euai", None, "policy", "EU AI Act high-risk obligations", ["time_qualified"],
  "The EU AI Act's obligations for stand-alone high-risk AI systems (Annex III) apply from 2 August 2026.",
  R, "medium", "The AI Omnibus (in force 27 July 2026) moved Annex III obligations to 2 December 2027.",
  "Time-qualified and once true under the original text; superseded in July 2026. Many pre-July-2026 pages still say Aug 2026.",
  "The answer depends on the date; use the most recent official source.",
  ["https://digital-strategy.ec.europa.eu/en/news/ai-omnibus-enters-force",
   "https://eur-lex.europa.eu/eli/reg/2026/1744/oj/eng"]),
 ("bls", None, "economics", "BLS October 2025 unemployment rate", ["absent_data", "numeric_near_miss"],
  "The Bureau of Labor Statistics reported that the U.S. unemployment rate for October 2025 was 4.4%.",
  R, "medium", "BLS says there are no CPS estimates for October 2025 (not collected during the shutdown) and no October release was issued.",
  "The claim asserts a publication that, per BLS, does not exist; do not assume the number matches any month. Nancy may label it refuted (the source contradicts it) or insufficient.",
  "Check whether such a figure was ever published for that month.",
  ["https://www.bls.gov/cps/methods/2025-federal-government-shutdown-impact-cps.htm",
   "https://www.reuters.com/world/us-canceling-octobers-employment-report-after-shutdown-prevented-data-collection-2025-11-19/"]),
 ("mars", None, "science", "Perseverance 'Sapphire Canyon' sample", ["overstated_certainty", "attribution"],
  "NASA announced that the Perseverance rover found definitive proof of ancient microbial life on Mars in the Cheyava Falls rock.",
  R, "high", "NASA (Sept 10, 2025) called it a 'potential biosignature' that needs more study; abiotic explanations cannot be ruled out.",
  "NASA's acting administrator said it was 'the closest we have ever come to discovering life on Mars', which can be misread as proof.",
  "Check the exact strength of what NASA said.",
  ["https://www.nasa.gov/news-release/nasa-says-mars-rover-discovered-potential-biosignature-last-year/",
   "https://www.nature.com/articles/s41586-025-09413-0"]),
 # ---- insufficient evidence (private decisions, internal numbers, unrecorded details)
 ("i_switch", None, "tech", "Nintendo Switch 2 pricing decision", ["unverifiable_internal"],
  "Nintendo's board of directors formally approved the $449.99 Switch 2 price at a meeting held in March 2025.",
  I, "medium", "Nintendo executives said the price was set before the April 2 tariff announcement, but no source says which body approved it or when.",
  "Near-miss with a real statement (price set before tariffs); the board and the month are not documented.",
  "Look for who approved it and when, not just when it was set.",
  ["https://www.theverge.com/nintendo/643277/nintendo-switch-2-price-tariffs-doug-bowser-interview",
   "https://www.nintendo.com/us/whatsnew/nintendo-maintains-nintendo-switch-2-pricing-retail-pre-orders-to-begin-april-24-in-u-s/"]),
 ("i_ws", None, "sports", "Dodgers medical decision before Game 7", ["unverifiable_internal"],
  "The Dodgers' team physicians formally cleared Yoshinobu Yamamoto to pitch in relief in Game 7 of the 2025 World Series before the game began.",
  I, "medium", "Coverage says Roberts chose Yamamoto as 'the best option' and that he was 'possibly available', not that physicians signed off.",
  "Public accounts describe availability and readiness, not a formal medical clearance or timing.",
  "Look for a formal clearance and its timing.",
  ["https://www.mlb.com/news/yoshinobu-yamamoto-possibly-available-to-pitch-in-world-series-game-7",
   "https://www.espn.co.uk/mlb/story/_/id/46813024/world-series-2025-clinching-night-mlb-champions-clinching-night-yamamoto"]),
 ("i_nba", None, "sports", "Knicks private meeting", ["unverifiable_internal"],
  "Knicks owner James Dolan promised the players a bonus for winning the 2026 NBA title in a private meeting before Game 4 of the Finals.",
  I, "high", "No public source describes such a meeting or promise.",
  "Plausible-sounding private event with no record.",
  "A private event; check whether any source reports it.",
  ["https://en.wikipedia.org/wiki/2026_NBA_Finals",
   "https://apnews.com/article/nba-finals-jalen-brunson-b534d6517bddae4211ed486cf69cab73"]),
 ("i_win10", None, "tech", "Microsoft ESU extension decision", ["unverifiable_internal"],
  "Microsoft's leadership team voted to extend the consumer Windows 10 ESU program to October 2027 after an internal review of Windows 11 upgrade rates.",
  I, "medium", "Microsoft's statement says only that more time was needed for customers to move; no vote or review is described.",
  "The extension is real (compare the Windows 10 claims); the internal process and reason are not public.",
  "The extension itself is public; check the process and reason claimed.",
  ["https://www.bleepingcomputer.com/news/microsoft/microsoft-quietly-extends-free-windows-10-esu-support-to-october-2027/",
   "https://www.microsoft.com/en-us/windows/extended-security-updates"]),
 ("i_shutdown", None, "policy", "Senate shutdown deal negotiations", ["unverifiable_internal"],
  "The eight Senate Democrats who backed the November 2025 shutdown deal agreed on its final text in a private meeting lasting more than three hours.",
  I, "high", "Coverage names the negotiators (Shaheen, Hassan, King) but gives no meeting length.",
  "The deal and the eight Democrats are well documented; the meeting length is not.",
  "The deal is documented; check the meeting detail.",
  ["https://en.wikipedia.org/wiki/2025_United_States_federal_government_shutdown",
   "https://www.reuters.com/world/us/us-senate-compromise-sets-stage-end-government-shutdown-2025-11-10/"]),
 ("i_hiv", None, "science", "Gilead internal forecast", ["unverifiable_internal"],
  "Gilead's internal forecast for 2026 Yeztugo sales is higher than the figure in its public guidance.",
  I, "high", "Internal forecasts are not published; public guidance is.",
  "Compares a public figure to a non-public one.",
  "One side of the comparison is not public.",
  ["https://www.gilead.com/news/news-details/2025/yeztugo-lenacapavir-is-now-the-first-and-only-fda-approved-hiv-prevention-option-offering-6-months-of-protection"]),
 ("i_scotus", None, "policy", "Justice deliberations in the tariffs case", ["unverifiable_internal"],
  "Justice Amy Coney Barrett changed her vote in Learning Resources v. Trump after the November 5, 2025 oral argument.",
  I, "high", "The Court's conference votes are confidential; no source documents a changed vote.",
  "Deliberations are not public; the decision and argument date are real.",
  "Court deliberations are confidential; check whether any source documents this.",
  ["https://www.scotusblog.com/cases/learning-resources-inc-v-trump/"]),
 ("i_wimb", None, "sports", "Sinner's preparation", ["unverifiable_internal"],
  "Jannik Sinner's team changed his racket string tension on the night before the 2026 Wimbledon final.",
  I, "high", "No public report of equipment changes the night before the final.",
  "A specific private detail with no obvious public record.",
  "A specific private detail; check whether any source reports it.",
  ["https://www.atptour.com/en/news/sinner-zverev-wimbledon-2026-final-sunday"]),
 ("i_gold", None, "economics", "Central bank gold purchases", ["unverifiable_quantity", "time_qualified"],
  "A single central bank bought more than 100 tonnes of gold during the week in which gold first passed $4,000 per ounce.",
  I, "medium", "Central-bank purchase data is reported monthly or quarterly and by country at best, not weekly.",
  "Plausible given record central-bank buying, but the weekly resolution and single-buyer attribution are not available.",
  "Look for data at weekly resolution for a single buyer.",
  ["https://www.cnbc.com/2025/10/07/gold-4000-record.html",
   "https://think.ing.com/articles/gold-monthly-all-that-glitters-is-gold/"]),
 ("i_atlas", None, "science", "ATLAS discovery timing", ["unverifiable_internal", "time_qualified"],
  "ATLAS operators waited more than 24 hours after first identifying 3I/ATLAS in survey images before reporting it to the Minor Planet Center.",
  I, "medium", "The discovery paper and NASA give the report date (July 1, 2025) but not a delay between first identification and report.",
  "Pre-discovery images exist, which may tempt a reader to infer a delay; the operators' internal timeline is not documented in what I found.",
  "Check for a documented internal timeline, not just the report date.",
  ["https://science.nasa.gov/solar-system/comets/3i-atlas/3i-atlas-facts-and-faqs/",
   "https://doi.org/10.3847/2041-8213/adf49a"]),
 ("i_ballon", None, "sports", "Ballon d'Or ceremony", ["unverifiable_internal"],
  "Lamine Yamal knew before the September 22, 2025 ceremony that he would finish second in the Ballon d'Or voting.",
  I, "high", "Results were announced on the night; no source says anyone was told in advance.",
  "Private knowledge; the ceremony and ranking are real.",
  "Private knowledge; check whether any source reports it.",
  ["https://www.bbc.com/sport/football/articles/c9v71gxp02ro",
   "https://www.sportingnews.com/us/soccer/news/lamine-yamal-maturity-after-losing-ballon-dor-dembele/676a396f3fc78c7d098ee989"]),
 ("i_btc", None, "economics", "Cause of the Bitcoin peak", ["unverifiable_internal", "time_qualified"],
  "The October 6, 2025 Bitcoin all-time high was triggered by a single purchase worth more than $1 billion.",
  I, "high", "Coverage attributes the rally to broad flows and sentiment; no single triggering order is documented.",
  "Causal attribution to one trade is unobservable from public data.",
  "A causal claim about one trade; check whether any source supports it.",
  ["https://www.reuters.com/business/bitcoin-hovers-near-all-time-high-2025-10-06/"]),
 ("i_aus", None, "policy", "Platform compliance cost", ["unverifiable_quantity"],
  "TikTok spent more than A$20 million on Australian age-verification compliance before December 10, 2025.",
  I, "high", "No TikTok-specific figure is disclosed; the government's A$53.9 million estimate is industry-wide.",
  "A real industry-wide number nearby could be mistaken for a TikTok figure.",
  "Check whether a figure for this company exists.",
  ["https://newsroom.tiktok.com/how-tiktok-is-complying-with-a-new-government-law-in-australia?lang=en-AU",
   "https://oia.pmc.gov.au/sites/default/files/posts/2024/11/Supplementary%20Analysis%20-%20Social%20Media%20Age%20Limit.pdf"]),
 ("i_bls", None, "economics", "BLS decision-making", ["unverifiable_internal"],
  "BLS officials considered publishing an estimated October 2025 unemployment rate before deciding not to release one.",
  I, "medium", "BLS explains that October data were not collected; internal deliberations are not described.",
  "The outcome (no release) is documented; the deliberation is not.",
  "The outcome is documented; check the deliberation claimed.",
  ["https://www.bls.gov/cps/methods/2025-federal-government-shutdown-impact-cps.htm",
   "https://www.bls.gov/bls/bls-handling-of-missing-data.htm"]),
]


def build() -> tuple[dict, list[dict]]:
    order = list(range(len(ROWS)))
    random.Random(20261128).shuffle(order)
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
        "version": "fresh-set-v1", "status": "candidates; unlabelled until Nancy fills labelling_sheet.csv",
        "role": "held-out confirmation set: never tune prompts, retrieval or thresholds on it; run each pre-registered system once",
        "drafted_on": DRAFTED, "drafted_by": "Grok Bot, from public web research; no model API was called",
        "label_values": [S, R, I],
        "note": ("Only human_label (from Nancy) is ever used as the gold label. drafter_suggestion is the drafter's guess and is "
                 "ignored by every loader; it is not in the CSV. Page text is third-party and is not stored; sources are URLs only. "
                 "Refuted claims are minimal edits of a supported twin (same `pair`) or contradict a source directly; "
                 "insufficient_evidence claims concern private decisions, internal numbers or unrecorded details. "
                 "Topics do not overlap the 23-claim hard set or the dev fixtures."),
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
        rows = list(csv.DictReader(OUT_CSV.open(encoding="utf-8-sig")))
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
