#!/usr/bin/env python3
"""Write candidates.json and labelling_sheet.csv for the fresh held-out set (fresh_set_v2).

Drafted 2026-11-28 from public web research (search + fetched pages); NO model API was called and no
page text is stored here, only claim text, source URLs and short notes. ``human_label`` is left empty on
purpose: only Nancy's labels are used by the evaluation. ``drafter_suggestion`` is the drafter's guess, kept
in candidates.json only (NOT in the CSV, so labelling is blind) and never read by any evaluation code.

Row order and ids are shuffled with a fixed seed so that neighbouring rows / id order do not reveal pairs or labels.

    .venv/bin/python data/dev/eval/fresh_set_v2/build_candidates.py        # refuses to overwrite a filled sheet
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
 ("cl_a", "cl", "sports", "2025/26 UEFA Champions League final", ["compound", "attribution", "time_qualified"],
  "Paris Saint-Germain retained the 2025/26 UEFA Champions League by beating Arsenal 1-1 after extra time and 4-3 on penalties in the final on 30 May 2026 at the Puskás Aréna in Budapest, after Kai Havertz had opened the scoring in the sixth minute.",
  S, "high", "UEFA.com match report: 1-1 at the Puskás Aréna on 30 May 2026; Havertz 6'; PSG won 4-3 on penalties.",
  "Compound (score, shoot-out, date, venue, first scorer). Those details sit in different parts of the match report; dates appear as 30 May and Saturday, May 30.",
  "Several parts: the score, how the tie was decided, the date and venue, and who scored first.",
  ["https://www.uefa.com/uefachampionsleague/news/02a5-20c02e59f219-15e92acdc717-1000--paris-retain-champions-league-holders-edge-arsenal-on-pena/",
   "https://www.uefa.com/uefachampionsleague/news/029c-1e9a2f63fe2d-ebf9ad643892-1000--2025-26-champions-league-all-the-results/"]),
 ("cl_b", "cl", "sports", "2025/26 UEFA Champions League final", ["compound", "attribution", "time_qualified"],
  "Paris Saint-Germain retained the 2025/26 UEFA Champions League by beating Arsenal 2-1 in regular time in the final on 30 May 2026 at the Puskás Aréna in Budapest, after Kai Havertz had opened the scoring in the sixth minute.",
  R, "high", "The final finished 1-1 after extra time and was decided 4-3 on penalties; Havertz's sixth-minute goal and the date/venue are right.",
  "Edited twin: a plausible 2-1 in regular time; the true ending was a shoot-out after 1-1.",
  "Several parts: the score, how the tie was decided, the date and venue, and who scored first.",
  ["https://www.uefa.com/uefachampionsleague/news/02a5-20c02e59f219-15e92acdc717-1000--paris-retain-champions-league-holders-edge-arsenal-on-pena/",
   "https://www.uefa.com/uefachampionsleague/news/029c-1e9a2f63fe2d-ebf9ad643892-1000--2025-26-champions-league-all-the-results/"]),
 ("f1_a", "f1", "sports", "2025 Formula 1 World Drivers' Championship", ["compound", "numeric_near_miss", "time_qualified"],
  "Lando Norris won the 2025 FIA Formula One World Drivers' Championship with 423 points, two ahead of Max Verstappen on 421, after finishing third in the Abu Dhabi Grand Prix on 7 December 2025.",
  S, "high", "FIA and Formula1.com: Norris 423, Verstappen 421, Piastri 410; Norris was third in Abu Dhabi on 7 December 2025, Verstappen won the race.",
  "Compound championship result + points + finishing position on a named date. Nearby figures (410, 421, 423) are easy to swap.",
  "Check the champion, the points gap, and what happened in the final race.",
  ["https://www.fia.com/news/f1-norris-crowned-fia-formula-one-world-champion-verstappen-takes-abu-dhabi-win",
   "https://www.formula1.com/en/results/2025/drivers"]),
 ("f1_b", "f1", "sports", "2025 Formula 1 World Drivers' Championship", ["compound", "numeric_near_miss", "time_qualified"],
  "Max Verstappen won the 2025 FIA Formula One World Drivers' Championship with 423 points, two ahead of Lando Norris on 421, after winning the Abu Dhabi Grand Prix on 7 December 2025.",
  R, "high", "Verstappen won the Abu Dhabi race but finished second in the championship on 421; Norris was champion on 423 after finishing third.",
  "Edited twin: the race winner is a plausible champion; the points are assigned to the wrong driver.",
  "Check the champion, the points gap, and what happened in the final race.",
  ["https://www.fia.com/news/f1-norris-crowned-fia-formula-one-world-champion-verstappen-takes-abu-dhabi-win",
   "https://www.bbc.com/sport/formula1/articles/czrk61y2nyjo"]),
 ("stanley_a", "stanley", "sports", "2026 Stanley Cup Final", ["compound", "attribution"],
  "The Carolina Hurricanes defeated the Vegas Golden Knights 4-2 in the 2026 Stanley Cup Final, winning Game 6 by a score of 3-0 on June 14, 2026, with Jordan Staal awarded the Conn Smythe Trophy.",
  S, "high", "NHL.com and AP: Hurricanes won the series 4-2; Game 6 was a 3-0 shutout on 14 June 2026 in Las Vegas; Staal won the Conn Smythe.",
  "Compound series result + clinching-game score and date + playoff MVP. Those facts are spread across the recap and the schedule page.",
  "Three parts: the series result, the Game 6 score and date, and who was playoff MVP.",
  ["https://www.nhl.com/hurricanes/news/carolina-hurricanes-win-2026-stanley-cup-final",
   "https://www.nhl.com/news/topic/playoffs/2026-stanley-cup-final-schedule-television-results",
   "https://apnews.com/article/hurricanes-golden-knights-score-stanley-cup-3877d81383e8dfa19c7f118bd7751962"]),
 ("stanley_b", "stanley", "sports", "2026 Stanley Cup Final", ["compound", "attribution"],
  "The Carolina Hurricanes defeated the Vegas Golden Knights 4-2 in the 2026 Stanley Cup Final, winning Game 6 by a score of 3-0 on June 14, 2026, with Sebastian Aho awarded the Conn Smythe Trophy.",
  R, "high", "The series result and Game 6 score/date are right; the Conn Smythe Trophy went to Jordan Staal, not Sebastian Aho.",
  "Edited twin: a plausible teammate (Aho) in an otherwise true compound claim.",
  "Three parts: the series result, the Game 6 score and date, and who was playoff MVP.",
  ["https://www.nhl.com/hurricanes/news/carolina-hurricanes-win-2026-stanley-cup-final",
   "https://www.nhl.com/gamecenter/car-vs-vgk/2026/06/14/2025030416"]),
 ("tdf_a", "tdf", "sports", "2026 Tour de France", ["compound", "numeric_near_miss"],
  "Tadej Pogacar won the 2026 Tour de France, his fifth overall title, finishing 6 minutes 26 seconds ahead of Remco Evenepoel after five stage wins and 17 days in the yellow jersey.",
  S, "high", "Official letour.fr recap (28 July 2026): fifth title (2020, 2021, 2024, 2025, 2026); 6'26\" ahead of Evenepoel; five stage wins; 17 days in yellow.",
  "Compound title-count + margin + stage wins + days in yellow, written in a long narrative with mixed formats (6'26\", 6 minutes 26 seconds, 6′26″).",
  "Several parts: how many Tours, the winning margin and who was second, stage wins, and days in yellow.",
  ["https://www.letour.fr/en/news/2026/maitre-tadej-1/1356656",
   "https://www.reuters.com/sports/pogacar-wins-record-equalling-fifth-tour-de-france-title-van-der-poel-takes-2026-07-26/"]),
 ("tdf_b", "tdf", "sports", "2026 Tour de France", ["compound", "numeric_near_miss"],
  "Tadej Pogacar won the 2026 Tour de France, his sixth overall title, finishing 6 minutes 26 seconds ahead of Jonas Vingegaard after five stage wins and 17 days in the yellow jersey.",
  R, "high", "It was his fifth title, not his sixth, and Evenepoel was second; Vingegaard was the usual rival and the 6'26\" margin is real.",
  "Edited twin: a sixth title is the natural next number, and Vingegaard is the familiar runner-up.",
  "Several parts: how many Tours, the winning margin and who was second, stage wins, and days in yellow.",
  ["https://www.letour.fr/en/news/2026/maitre-tadej-1/1356656",
   "https://www.bbc.com/sport/cycling/articles/c07r8d4d2z5o"]),
 ("boe_a", "boe", "economics", "Bank of England November 2026 Bank Rate decision", ["compound", "numeric_near_miss", "time_qualified"],
  "At its meeting ending on 4 November 2026, the Bank of England's Monetary Policy Committee voted 8-1 to increase Bank Rate by 0.25 percentage points, to 4%.",
  S, "high", "Bank of England minutes published 5 November 2026: majority 8-1 to raise Bank Rate by 0.25pp to 4%; one member preferred +0.5pp to 4.25%.",
  "Compound date + vote + size + new rate. Nearby figures are 3.75% (the previous rate) and 4.25% (the dissent). The meeting ended 4 November; the note was published 5 November.",
  "Check the date of the meeting, the vote, and whether Bank Rate was raised or cut, and to what level.",
  ["https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2026/november-2026",
   "https://www.bankofengland.co.uk/monetary-policy/the-interest-rate-bank-rate"]),
 ("boe_b", "boe", "economics", "Bank of England November 2026 Bank Rate decision", ["compound", "numeric_near_miss", "time_qualified"],
  "At its meeting ending on 4 November 2026, the Bank of England's Monetary Policy Committee voted 8-1 to cut Bank Rate by 0.25 percentage points, to 3.75%.",
  R, "high", "The vote and date are right, but the Committee raised Bank Rate to 4%; 3.75% was the previous rate.",
  "Edited twin: direction reversed onto the previous rate, which is a real nearby figure.",
  "Check the date of the meeting, the vote, and whether Bank Rate was raised or cut, and to what level.",
  ["https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2026/november-2026",
   "https://www.bbc.co.uk/news/live/cjkge7ykl9vkt"]),
 ("ecb_a", "ecb", "economics", "ECB interest rates 29 October 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "On 29 October 2026, the ECB Governing Council kept the deposit facility rate at 2.50%, the main refinancing operations rate at 2.65%, and the marginal lending facility rate at 2.90%.",
  S, "high", "ECB monetary policy decision of 29 October 2026 lists those three rates as unchanged.",
  "Three rates on one decision page; a nearby 25bp step would be a natural edit. Numbers appear as 2.50%, 2.65% and 2.90%.",
  "Check all three official rates and whether they were changed on that date.",
  ["https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.mp261029~9a493adf17.en.html",
   "https://www.ecb.europa.eu/press/accounts/2026/html/ecb.mg261126~ccf28c8071.en.html"]),
 ("ecb_b", "ecb", "economics", "ECB interest rates 29 October 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "On 29 October 2026, the ECB Governing Council raised the deposit facility rate to 2.75%, the main refinancing operations rate to 2.90%, and the marginal lending facility rate to 3.15%.",
  R, "high", "The Council kept all three rates unchanged at 2.50%, 2.65% and 2.90%; the claim applies a 25bp hike to each.",
  "Edited twin: a uniform 25bp hike, which was a live market question before the meeting.",
  "Check all three official rates and whether they were changed on that date.",
  ["https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.mp261029~9a493adf17.en.html"]),
 ("ubuntu_a", "ubuntu", "tech", "Ubuntu 26.04 LTS release", ["time_qualified", "compound"],
  "Ubuntu 26.04 LTS, codenamed Resolute Raccoon, was released on 23 April 2026, with five years of standard maintenance updates for Ubuntu Desktop, Server, Cloud, WSL and Core.",
  S, "high", "Canonical's ubuntu-announce mail of 23 April 2026 names Resolute Raccoon and five years of standard maintenance for those products (flavors 3 years; ESM is additional).",
  "Date + codename + length of standard support. 'Ten years of support' is a common mix-up with Ubuntu Pro/ESM, which the announce lists separately.",
  "Check the release date, the codename, and the length of standard (not paid add-on) maintenance.",
  ["https://lists.ubuntu.com/archives/ubuntu-announce/2026-April/000323.html",
   "https://documentation.ubuntu.com/release-notes/26.04/"]),
 ("ubuntu_b", "ubuntu", "tech", "Ubuntu 26.04 LTS release", ["time_qualified", "compound"],
  "Ubuntu 26.04 LTS, codenamed Resolute Raccoon, was released on 23 April 2026 and is supported for 10 years.",
  R, "medium", "The date and codename are right; the announce gives five years of standard maintenance, with extra security updates available through ESM. 'Supported for 10 years' may or may not be fair once Ubuntu Pro/ESM is counted — decide and say so in human_basis.",
  "Judgement call: standard maintenance is 5 years; Canonical also sells/offers ESM that extends security updates. Nancy decides whether 'supported for 10 years' is refuted or still supportable.",
  "Check the release date, the codename, and what 'supported for 10 years' refers to (standard updates vs a paid or add-on programme).",
  ["https://lists.ubuntu.com/archives/ubuntu-announce/2026-April/000323.html",
   "https://ubuntu.com/about/release-cycle"]),
 ("copernicus_a", "copernicus", "science", "2025 global temperature ranking (ERA5)", ["compound", "numeric_near_miss", "time_qualified"],
  "According to the Copernicus Climate Change Service ERA5 dataset, 2025 was the third-warmest year on record, with a global surface air temperature 1.47°C above the 1850-1900 average and 0.13°C cooler than 2024.",
  S, "high", "Copernicus release of 14 January 2026: ERA5 ranks 2025 third, 1.47°C above 1850-1900, 0.13°C below 2024 (1.60 C). Other datasets may rank 2025 second; this claim names ERA5.",
  "Compound ranking + two anomalies. 1.60°C is 2024's ERA5 figure and a near-miss. Ranking and the two deltas appear in different paragraphs.",
  "This claim is about the ERA5 dataset only; check the ranking and both temperature differences.",
  ["https://climate.copernicus.eu/copernicus-2025-was-third-hottest-year-record",
   "https://wmo.int/news/media-centre/wmo-confirms-2025-was-one-of-warmest-years-record"]),
 ("copernicus_b", "copernicus", "science", "2025 global temperature ranking (ERA5)", ["compound", "numeric_near_miss", "time_qualified"],
  "According to the Copernicus Climate Change Service ERA5 dataset, 2025 was the warmest year on record, with a global surface air temperature 1.60°C above the 1850-1900 average.",
  R, "high", "1.60°C and 'warmest year' are ERA5's figures for 2024; 2025 was third at 1.47°C, 0.13°C cooler.",
  "Edited twin: the previous year's official figures, which remain on the same page.",
  "This claim is about the ERA5 dataset only; check the ranking and the temperature difference.",
  ["https://climate.copernicus.eu/copernicus-2025-was-third-hottest-year-record"]),
 ("dma_a", "dma", "policy", "EU DMA fines on Google, July 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "On 23 July 2026, the European Commission fined Google 890 million euros for breaches of the Digital Markets Act, comprising 460 million euros for self-preferencing in Google Search and 430 million euros for anti-steering restrictions on Google Play.",
  S, "high", "Commission press release, 23 July 2026: two DMA decisions, 460 million (Search self-preferencing) and 430 million (Play anti-steering), totalling 890 million.",
  "The total and the two parts are in different paragraphs. Nearby older Google fines (for example under antitrust, not the DMA) are a distractor.",
  "Check the date, the legal instrument, the total, and the two component amounts.",
  ["https://digital-strategy.ec.europa.eu/en/news/commission-fines-google-eu890-million-breaches-digital-markets-act",
   "https://www.reuters.com/world/google-hit-with-1-billion-eu-fine-first-under-landmark-rules-2026-07-23/"]),
 ("dma_b", "dma", "policy", "EU DMA fines on Google, July 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "On 23 July 2026, the European Commission fined Google 790 million euros for breaches of the Digital Markets Act, comprising 460 million euros for self-preferencing in Google Search and 330 million euros for anti-steering restrictions on Google Play.",
  R, "high", "The date, instrument and the 460 million Search fine are right; the Play fine was 430 million and the total was 890 million, not 790 / 330.",
  "Edited twin: a 100-million-euro slip on one component and the total.",
  "Check the date, the legal instrument, the total, and the two component amounts.",
  ["https://digital-strategy.ec.europa.eu/en/news/commission-fines-google-eu890-million-breaches-digital-markets-act"]),
 ("cop30_a", "cop30", "policy", "COP30 Belém outcome on adaptation finance", ["compound", "numeric_near_miss", "time_qualified"],
  "COP30 in Belém, Brazil, concluded on 22 November 2025 with a Mutirão decision that called for a tripling of adaptation finance by 2035.",
  S, "high", "UN and UK Commons Library: talks overran and concluded on 22 November 2025 in Belém. Carbon Brief, citing the final Mutirão text: it calls for a tripling of adaptation finance with a 2035 target date (an earlier draft used 2030, and the baseline year was dropped).",
  "Date + instrument + the 2035 target. 2030 is a near-miss from an earlier draft and from LDC asks. 'Mutirão' and 'Belém Political Package' both appear in coverage.",
  "Check when the talks concluded, and what the formal decision said about adaptation finance and by when.",
  ["https://www.un.org/en/climatechange/cop30",
   "https://commonslibrary.parliament.uk/research-briefings/cbp-10402/",
   "https://www.carbonbrief.org/cop30-key-outcomes-agreed-at-the-un-climate-talks-in-belem"]),
 ("cop30_b", "cop30", "policy", "COP30 Belém outcome on adaptation finance", ["compound", "numeric_near_miss", "time_qualified"],
  "COP30 in Belém, Brazil, concluded on 22 November 2025 with a Mutirão decision that called for a tripling of adaptation finance by 2030.",
  R, "high", "The date and the 'tripling of adaptation finance' language are right; the final target date was 2035, after a draft that had used 2030.",
  "Edited twin: 2030 is a real nearby date from an earlier draft and from developing-country proposals.",
  "Check when the talks concluded, and what the formal decision said about adaptation finance and by when.",
  ["https://www.carbonbrief.org/cop30-key-outcomes-agreed-at-the-un-climate-talks-in-belem",
   "https://commonslibrary.parliament.uk/research-briefings/cbp-10402/"]),
 ("juice", None, "science", "Juice Earth gravity-assist flyby, September 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "ESA's Jupiter Icy Moons Explorer (Juice) made a gravity-assist Earth flyby on 28 September 2026, with closest approach at 11:45 UTC about 8,640 kilometres above the Indian Ocean, increasing the spacecraft's velocity by 3.5 km/s.",
  S, "high", "ESA article published 28 September 2026: closest approach 13:45 CEST (11:45 UTC) at 8640 km over the Indian Ocean; deflected 20 degrees and +3.5 km/s. A later Earth flyby is scheduled for January 2029.",
  "Long compound with mixed units and time zones (8640 km vs 8,640 kilometres; 11:45 UTC vs 13:45 CEST). Do not confuse this flyby with the later 2029 Earth flyby.",
  "Several parts: the date, the closest-approach time and altitude, and the change in velocity.",
  ["https://www.esa.int/articles/about-us/directorates/science/juice/successful-earth-flyby-improves-juice-s-course-to-jupiter"]),
 ("java", None, "tech", "JDK 25 general availability", ["time_qualified"],
  "JDK 25, a long-term support release, reached general availability on 16 September 2025.",
  S, "high", "OpenJDK project page: GA on 16 September 2025; 'JDK 25 will be a long-term support (LTS) release from most vendors.' Oracle announced availability the same day.",
  "Date formats vary (16 September 2025 vs Sep 16, 2025). Oracle also describes at least eight years of its own LTS offering, which is a different claim.",
  "Check the general-availability date and whether 25 is described as a long-term support release.",
  ["https://openjdk.org/projects/jdk/25/",
   "https://www.oracle.com/news/announcement/oracle-releases-java-25-2025-09-16/"]),
 ("cpi", None, "economics", "UK CPI September 2026", ["numeric_near_miss", "time_qualified"],
  "The UK Office for National Statistics reported that the Consumer Prices Index rose by 3.5% in the 12 months to September 2026, up from 3.1% in August.",
  S, "high", "ONS bulletin released 21 October 2026: CPI 3.5% in the 12 months to September 2026, up from 3.1% in August. CPIH was 3.6% (from 3.3%), a nearby distractor.",
  "CPI vs CPIH (3.6%) is the main near-miss; monthly 0.4% is another figure on the same page.",
  "Use the CPI 12-month rate, not CPIH, and check both September and the previous month.",
  ["https://www.ons.gov.uk/economy/inflationandpriceindices/bulletins/consumerpriceinflation/september2026"]),
 ("pixel", None, "tech", "Pixel 10 US starting price", ["numeric_near_miss", "time_qualified"],
  "Google announced that the Pixel 10 starts at $999 in the United States, with preorders opening on August 20, 2025 and the phones going on sale on August 28, 2025.",
  R, "high", "Google's 20 August 2025 blog: Pixel 10, Pixel 10 Pro and Pixel 10 Pro XL start at $799, $999 and $1,199; preorder the same day, on shelves 28 August. $999 is the Pro starting price.",
  "The dates are right; the swapped figure is a real nearby price from the same sentence.",
  "Check the starting price of the base Pixel 10, not a Pro model, and the preorder and on-sale dates.",
  ["https://blog.google/products-and-platforms/devices/pixel/google-pixel-10-pro-xl/"]),
 ("cop30_fossil", None, "policy", "COP30 formal decision on a fossil-fuel roadmap", ["overstated_certainty", "time_qualified"],
  "The formal COP30 Mutirão decision adopted in Belém on 22 November 2025 included a negotiated roadmap to transition away from fossil fuels.",
  R, "medium", "UK Commons Library and Carbon Brief: no consensus on a fossil-fuel phase-out or roadmap in the final formal text. The presidency announced two roadmaps (fossil fuels and forests) outside the formal UN decision. Decide whether a presidency side-roadmap counts; the claim is about the formal decision.",
  "Judgement call: unofficial presidency roadmaps were announced, but the formal negotiated decision did not include one. Label from the formal text unless you have a reason not to, and say so in human_basis.",
  "The claim is about the formal negotiated decision, not a side announcement by the presidency. Check both.",
  ["https://commonslibrary.parliament.uk/research-briefings/cbp-10402/",
   "https://www.carbonbrief.org/cop30-key-outcomes-agreed-at-the-un-climate-talks-in-belem",
   "https://www.un.org/en/climatechange/cop30"]),
 ("wmo_third", None, "science", "WMO 2025 temperature ranking", ["overstated_certainty", "attribution", "time_qualified"],
  "The World Meteorological Organization confirmed that 2025 was the third-warmest year on record.",
  R, "medium", "WMO (14 January 2026) said 2025 was 'one of the three warmest years on record': 2 of 8 datasets ranked it second, 6 of 8 ranked it third, and the consolidated anomaly was 1.44°C ± 0.13 C. Whether 'confirmed that 2025 was the third-warmest' is refuted or insufficient is a judgement; it did not rank 2025 as the single third-warmest year across all datasets.",
  "Judgement call: WMO did not give a single official rank of 'third'; some datasets say second, most say third, and the headline is 'one of the three warmest'. Decide and explain in human_basis.",
  "Read the WMO announcement itself, not only a Copernicus headline, and note how the ranking is described.",
  ["https://wmo.int/news/media-centre/wmo-confirms-2025-was-one-of-warmest-years-record",
   "https://climate.copernicus.eu/copernicus-2025-was-third-hottest-year-record"]),
 ("cl_i", None, "sports", "Champions League final preparation", ["unverifiable_internal"],
  "Mikel Arteta and Luis Enrique agreed the penalty-taker lists for the 2025/26 Champions League final in a private meeting the morning of the match.",
  I, "high", "The public record covers the match and the shoot-out, not a private meeting between the two managers about penalty orders.",
  "The outcome of the shoot-out is documented; the deliberation claimed is not.",
  "The match is documented; check whether the meeting claimed is a public fact.",
  ["https://www.uefa.com/uefachampionsleague/news/02a5-20c02e59f219-15e92acdc717-1000--paris-retain-champions-league-holders-edge-arsenal-on-pena/"]),
 ("f1_i", None, "sports", "McLaren Abu Dhabi 2025 team orders", ["unverifiable_internal"],
  "McLaren told Oscar Piastri, in a pre-race briefing that was not released publicly, to let Lando Norris through if needed during the 2025 Abu Dhabi Grand Prix.",
  I, "high", "The public championship result and race order are documented; an unreleased pre-race briefing is not.",
  "Public team radio during the race is not the same as a private pre-race instruction.",
  "The race result is documented; check whether this briefing was published.",
  ["https://www.fia.com/news/f1-norris-crowned-fia-formula-one-world-champion-verstappen-takes-abu-dhabi-win"]),
 ("stanley_i", None, "sports", "Hurricanes bonus before Game 6", ["unverifiable_internal"],
  "Hurricanes ownership promised the players a cash bonus in a private meeting before Game 6 of the 2026 Stanley Cup Final.",
  I, "high", "The series result is public; a private bonus promise is not a published fact.",
  "A championship is documented; a private promise is not.",
  "The series is documented; check whether this meeting or promise was published.",
  ["https://www.nhl.com/hurricanes/news/carolina-hurricanes-win-2026-stanley-cup-final"]),
 ("tdf_i", None, "sports", "UAE Team Emirates race plan", ["unverifiable_internal"],
  "UAE Team Emirates directors voted at a private meeting in June 2026 to change Tadej Pogacar's race plan for the Alps in the Tour de France.",
  I, "high", "The race result is public; an internal June vote on race tactics is not.",
  "The outcome of the race is documented; the deliberation claimed is not.",
  "The race is documented; check whether this vote was published.",
  ["https://www.letour.fr/en/news/2026/maitre-tadej-1/1356656"]),
 ("boe_i", None, "economics", "MPC pre-meeting discussion", ["unverifiable_internal"],
  "The eight Bank of England MPC members who voted to raise Bank Rate to 4% in November 2026 agreed that decision in a private discussion the evening before the meeting ending 4 November.",
  I, "high", "The minutes record the vote at the meeting; they do not document a private pre-meeting agreement among the eight.",
  "The vote is public; a private prior agreement is not.",
  "The published vote is documented; check whether a prior private agreement is.",
  ["https://www.bankofengland.co.uk/monetary-policy-summary-and-minutes/2026/november-2026"]),
 ("ecb_i", None, "economics", "ECB straw poll before the October 2026 hold", ["unverifiable_internal"],
  "A majority of the ECB Governing Council favoured a 25 basis-point rate increase in an informal straw poll before deciding to hold rates on 29 October 2026.",
  I, "high", "The published decision was a hold; an informal straw poll is not in the press release or, typically, the accounts.",
  "The decision is public; an informal straw poll is not usually published as a count.",
  "The published decision is documented; check whether a straw poll was published.",
  ["https://www.ecb.europa.eu/press/pr/date/2026/html/ecb.mp261029~9a493adf17.en.html"]),
 ("ubuntu_i", None, "tech", "Canonical codename decision", ["unverifiable_internal"],
  "Canonical's board of directors formally approved the Resolute Raccoon codename for Ubuntu 26.04 LTS at a meeting in January 2026.",
  I, "high", "The public announce uses the codename; a January board vote is not a published fact.",
  "The official name is documented; the internal approval meeting is not.",
  "The codename is public; check whether this board meeting was published.",
  ["https://lists.ubuntu.com/archives/ubuntu-announce/2026-April/000323.html"]),
 ("java_i", None, "tech", "Oracle internal JDK 25 support target", ["unverifiable_internal"],
  "Oracle's Java leadership set an internal target of at least 12 years of support for JDK 25 before announcing long-term support of at least eight years.",
  I, "high", "Oracle's public LTS commitment is 'at least eight years' (NFTC until September 2028, OTN planned until at least September 2033). An internal 12-year target is not published.",
  "The public support window is documented; the internal target is not.",
  "The public support commitment is documented; check whether an internal 12-year target was published.",
  ["https://www.oracle.com/news/announcement/oracle-releases-java-25-2025-09-16/"]),
 ("copernicus_i", None, "science", "Copernicus 2025 ranking deliberation", ["unverifiable_internal"],
  "Copernicus scientists considered publishing 2025 as jointly second-warmest with 2023 in ERA5, before releasing it as the third-warmest year.",
  I, "high", "The published ERA5 ranking is third, 0.01°C cooler than 2023. Internal debate about a joint ranking is not in the public release.",
  "The published ranking is documented; the deliberation is not.",
  "The published ranking is documented; check whether this internal consideration was published.",
  ["https://climate.copernicus.eu/copernicus-2025-was-third-hottest-year-record"]),
 ("dma_i", None, "policy", "Commission draft fine on Google", ["unverifiable_internal", "unverifiable_quantity"],
  "European Commission officials considered a Digital Markets Act fine on Google of more than 1 billion euros in 2026 before settling on 890 million euros.",
  I, "high", "The published fine is 890 million euros. Draft or considered amounts are typically internal.",
  "The outcome is documented; the amount considered internally is not.",
  "The published fine is documented; check whether a higher draft figure was published.",
  ["https://digital-strategy.ec.europa.eu/en/news/commission-fines-google-eu890-million-breaches-digital-markets-act"]),
 ("juice_i", None, "science", "Juice flyby altitude options", ["unverifiable_internal"],
  "ESA flight-dynamics engineers considered a closest-approach altitude below 8,000 kilometres for the 28 September 2026 Juice Earth flyby before choosing about 8,640 kilometres.",
  I, "high", "The flown altitude is published; alternative altitudes that were considered are not.",
  "The flown trajectory is documented; options considered earlier are not.",
  "The flown altitude is documented; check whether earlier options were published.",
  ["https://www.esa.int/articles/about-us/directorates/science/juice/successful-earth-flyby-improves-juice-s-course-to-jupiter"]),
 ("cpi_i", None, "economics", "ONS September 2026 CPI timing", ["unverifiable_internal"],
  "ONS staff considered delaying the September 2026 Consumer Prices Index bulletin because of concerns about the quality of energy-price data.",
  I, "high", "The bulletin was published on 21 October 2026. An internal discussion about delay or data quality is not in the release.",
  "The published bulletin is documented; an internal delay discussion is not.",
  "The publication is documented; check whether this internal discussion was published.",
  ["https://www.ons.gov.uk/economy/inflationandpriceindices/bulletins/consumerpriceinflation/september2026"]),
 ("cop30_i", None, "policy", "COP30 presidency closed-door assurance", ["unverifiable_internal"],
  "The Brazilian COP30 presidency told a closed-door meeting of heads of delegation on the final day that a fossil-fuel roadmap would be added to the formal Mutirão decision.",
  I, "high", "The formal decision did not include such a roadmap; a closed-door assurance that it would be added is not a published, checkable statement.",
  "The formal outcome is documented; a closed-door assurance is not.",
  "The formal decision is documented; check whether this closed-door statement was published.",
  ["https://commonslibrary.parliament.uk/research-briefings/cbp-10402/",
   "https://www.carbonbrief.org/cop30-key-outcomes-agreed-at-the-un-climate-talks-in-belem"]),
 ("pixel_i", None, "tech", "Pixel 10 pricing decision", ["unverifiable_internal"],
  "Google's hardware leadership formally approved the $799 Pixel 10 starting price at a meeting held in June 2025.",
  I, "high", "The public starting price is $799; a June 2025 approval meeting is not a published fact.",
  "The announced price is documented; the internal approval meeting is not.",
  "The announced price is public; check whether this meeting was published.",
  ["https://blog.google/products-and-platforms/devices/pixel/google-pixel-10-pro-xl/"]),
]


def build() -> tuple[dict, list[dict]]:
    order = list(range(len(ROWS)))
    random.Random(202611282).shuffle(order)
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
        "version": "fresh-set-v2", "status": "candidates; unlabelled until Nancy fills labelling_sheet.csv",
        "role": "held-out confirmation set: never tune prompts, retrieval or thresholds on it; run each pre-registered system once",
        "drafted_on": DRAFTED, "drafted_by": "Grok Bot, from public web research; no model API was called",
        "label_values": [S, R, I],
        "note": ("Only human_label (from Nancy) is ever used as the gold label. drafter_suggestion is the drafter's guess and is "
                 "ignored by every loader; it is not in the CSV. Page text is third-party and is not stored; sources are URLs only. "
                 "Refuted claims are minimal edits of a supported twin (same `pair`) or contradict a source directly; "
                 "insufficient_evidence claims concern private decisions, internal numbers or unrecorded details. "
                 "Topics do not overlap the 23-claim hard set, fresh_set_v1, or the dev fixtures."),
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
