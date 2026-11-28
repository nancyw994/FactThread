#!/usr/bin/env python3
"""Write candidates.json and labelling_sheet.csv for the fresh held-out set (fresh_set_v3).

Drafted 2026-11-28 from public web research (search + fetched pages); NO model API was called and no
page text is stored here, only claim text, source URLs and short notes. ``human_label`` is left empty on
purpose: only Nancy's labels are used by the evaluation. ``drafter_suggestion`` is the drafter's guess, kept
in candidates.json only (NOT in the CSV, so labelling is blind) and never read by any evaluation code.

Row order and ids are shuffled with a fixed seed so that neighbouring rows / id order do not reveal pairs or labels.

    .venv/bin/python data/dev/eval/fresh_set_v3/build_candidates.py        # refuses to overwrite a filled sheet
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
SEED = 202611289

# (key, pair, domain, topic, types, claim, suggestion, confidence, why, tricky_note, sheet_note, [sources])
ROWS = [
 ("bepi_a", "bepi", "space", "BepiColombo Mercury orbit insertion, November 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "BepiColombo entered orbit around Mercury on 21 November 2026 using weak stability capture, but its planned 37-minute thruster burn ended early because of a software fault, delivering about 77% of the planned velocity change and leaving the spacecraft in a 75-hour orbit instead of the planned 58-hour orbit.",
  S, "high", "ESA (23 Nov 2026): MOI on 21 Nov; weak stability capture; 37-minute burn cut short by a software glitch; ~77% of the planned velocity change; 75-hour orbit instead of 58-hour.",
  "Compound (date, technique, burn length, fault cause, percentage, two orbit periods). The two orbit periods are easy to swap; the facts sit in different parts of the ESA article and its update page.",
  "Several parts: the date, the technique, what went wrong with the burn, and the two orbit periods.",
  ["https://www.esa.int/articles/about-us/directorates/operations/bepicolombo-safely-in-mercury-orbit-despite-unexpected-challenge",
   "https://www.esa.int/articles/about-us/directorates/science/bepicolombo/latest-updates-bepicolombo-s-arrival-at-mercury"]),
 ("bepi_b", "bepi", "space", "BepiColombo Mercury orbit insertion, November 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "BepiColombo entered orbit around Mercury on 21 November 2026 using weak stability capture, but its planned 37-minute thruster burn ended early because of a software fault, delivering about 77% of the planned velocity change and leaving the spacecraft in a 58-hour orbit instead of the planned 75-hour orbit.",
  R, "high", "ESA: the spacecraft entered a 75-hour orbit rather than the originally planned 58-hour orbit; the twin swaps the two periods.",
  "Edited twin: the two orbit periods are swapped; everything else is true.",
  "Several parts: the date, the technique, what went wrong with the burn, and the two orbit periods.",
  ["https://www.esa.int/articles/about-us/directorates/operations/bepicolombo-safely-in-mercury-orbit-despite-unexpected-challenge",
   "https://www.esa.int/articles/about-us/directorates/science/bepicolombo/latest-updates-bepicolombo-s-arrival-at-mercury"]),
 ("osc_a", "osc", "culture", "98th Academy Awards, March 2026", ["compound", "attribution", "time_qualified"],
  "At the 98th Academy Awards on 15 March 2026, One Battle After Another won Best Picture and five other Oscars, six in total, while Sinners won four, including Best Actor for Michael B. Jordan.",
  S, "high", "Reuters/NPR/Oscars.org: One Battle After Another won six (picture, director, supporting actor, adapted screenplay, editing, casting); Sinners four; Michael B. Jordan won Best Actor.",
  "Compound award counts for two films plus a named acting winner. The winners list is a long page of categories.",
  "Several parts: the Best Picture winner, how many awards each film won, and who won Best Actor.",
  ["https://www.oscars.org/oscars/ceremonies/2026",
   "https://www.reuters.com/lifestyle/oscars-2026-winners-list-sinners-one-battle-after-another-sweep-2026-03-16/",
   "https://www-s4.npr.org/2026/03/15/nx-s1-5739287/oscars-2026-winners-list-best-picture-actor-actress"]),
 ("osc_b", "osc", "culture", "98th Academy Awards, March 2026", ["compound", "attribution", "time_qualified"],
  "At the 98th Academy Awards on 15 March 2026, One Battle After Another won Best Picture and five other Oscars, six in total, while Sinners won four, including Best Actor for Leonardo DiCaprio.",
  R, "high", "Michael B. Jordan (Sinners) won Best Actor; DiCaprio was nominated for One Battle After Another and did not win.",
  "Edited twin: a plausible nominee (DiCaprio) replaces the real winner.",
  "Several parts: the Best Picture winner, how many awards each film won, and who won Best Actor.",
  ["https://www.oscars.org/oscars/ceremonies/2026",
   "https://www.reuters.com/lifestyle/oscars-2026-winners-list-sinners-one-battle-after-another-sweep-2026-03-16/"]),
 ("eur_a", "eur", "culture", "Eurovision Song Contest 2026", ["compound", "numeric_near_miss", "attribution"],
  "Bulgaria won the 70th Eurovision Song Contest in Vienna on 16 May 2026 with DARA's 'Bangaranga', scoring 516 points, 173 ahead of second-placed Israel, the biggest winning margin in the contest's history.",
  S, "high", "Eurovision.com and BBC: Bulgaria 516, Israel 343 (a 173-point gap), Romania 296; the 173-point lead beat the 169-point record of Moscow 2009.",
  "Compound (winner, song, date, points, margin, record). The margin is a computed figure and the runner-up's points are on a separate scoreboard.",
  "Several parts: the winner, the song, the date, the points, the runner-up and the margin.",
  ["https://www.eurovision.com/stories/who-is-dara-intro-to-vienna-2026-eurovision-winner/",
   "https://www.eurovision.com/eurovision-song-contest/vienna-2026/vienna-2026-grand-final/",
   "https://www.bbc.com/news/live/cm2p9xmmpylt"]),
 ("eur_b", "eur", "culture", "Eurovision Song Contest 2026", ["compound", "numeric_near_miss", "attribution"],
  "Bulgaria won the 70th Eurovision Song Contest in Vienna on 16 May 2026 with DARA's 'Bangaranga', scoring 516 points, 173 ahead of second-placed Romania, the biggest winning margin in the contest's history.",
  R, "high", "Israel was second with 343; Romania was third with 296, so 173 is the gap to Israel, not Romania.",
  "Edited twin: the right margin attached to the wrong runner-up.",
  "Several parts: the winner, the song, the date, the points, the runner-up and the margin.",
  ["https://www.bbc.com/news/live/cm2p9xmmpylt",
   "https://www.eurovision.com/eurovision-song-contest/vienna-2026/vienna-2026-grand-final/"]),
 ("hun_a", "hun", "politics", "Hungary parliamentary election, 12 April 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "In Hungary's parliamentary election of 12 April 2026, Tisza won 141 of the 199 seats on 53.18% of the vote, enough for a two-thirds majority, while Fidesz-KDNP won 52 seats and Mi Hazánk six.",
  S, "high", "Fondation Robert Schuman / vtr.valasztas.hu: Tisza 141 seats, 53.18%; Fidesz-KDNP 52; Mi Hazánk 6; two thirds of 199 is 133.",
  "Compound (date, seat counts for three parties, vote share). 'Two-thirds' needs the total (199) and the 133 threshold, which are in different places.",
  "Several parts: the date, the seats and vote share for Tisza, and the seats for the other two parties.",
  ["https://server.www.robert-schuman.eu/storage/en/doc/oee/oee-6785-en.pdf",
   "https://vtr.valasztas.hu/ogy2026"]),
 ("hun_b", "hun", "politics", "Hungary parliamentary election, 12 April 2026", ["compound", "numeric_near_miss", "time_qualified"],
  "In Hungary's parliamentary election of 12 April 2026, Tisza won 141 of the 199 seats on 53.18% of the vote, short of a two-thirds majority, while Fidesz-KDNP won 52 seats and Mi Hazánk six.",
  R, "high", "141 of 199 exceeds the 133 seats needed for two thirds; Fondation Robert Schuman says Tisza secured a two-thirds majority.",
  "Edited twin: 'enough for' becomes 'short of'; the numbers are unchanged, so the contradiction needs the 133 threshold.",
  "Several parts: the date, the seats and vote share for Tisza, and the seats for the other two parties.",
  ["https://server.www.robert-schuman.eu/storage/en/doc/oee/oee-6785-en.pdf"]),
 ("mas_a", "mas", "sports", "2026 Masters Tournament", ["compound", "numeric_near_miss", "attribution"],
  "Rory McIlroy won the 2026 Masters on 12 April by one stroke over Scottie Scheffler, finishing at 12-under 276 after a closing 71, and became only the fourth player to win back-to-back Masters titles.",
  S, "high", "Masters.com (12 Apr 2026): 12-under 276, closing 71, one stroke ahead of Scheffler; the fourth to win back-to-back after Nicklaus, Faldo and Woods.",
  "Compound (date, margin, runner-up, score, round score, back-to-back count). The facts come from one long article.",
  "Several parts: the date, the margin and the runner-up, the score, and the back-to-back claim.",
  ["https://www.masters.com/en_US/news/articles/2026-04-12/2026-04-12_2026-04-12_mcilroy_makes_history_once_again.html",
   "https://apnews.com/article/masters-rory-mcilroy-augusta-national-a5c166f7b21b4bc942155b82250e3554"]),
 ("mas_b", "mas", "sports", "2026 Masters Tournament", ["compound", "numeric_near_miss", "attribution"],
  "Rory McIlroy won the 2026 Masters on 12 April by one stroke over Cameron Young, finishing at 12-under 276 after a closing 71, and became only the fourth player to win back-to-back Masters titles.",
  R, "high", "Scheffler was second at 11-under; Cameron Young tied for third at 10-under.",
  "Edited twin: a real contender from the final pairing replaces the true runner-up.",
  "Several parts: the date, the margin and the runner-up, the score, and the back-to-back claim.",
  ["https://www.masters.com/en_US/news/articles/2026-04-12/2026-04-12_2026-04-12_mcilroy_makes_history_once_again.html"]),
 ("six_a", "six", "sports", "2026 Six Nations final round", ["compound", "attribution", "time_qualified"],
  "France won the 2026 Six Nations by beating England 48-46 in Paris on the final weekend with a late Thomas Ramos penalty, while Ireland beat Scotland 43-21 in Dublin to win the Triple Crown.",
  S, "high", "BBC Sport (16 Mar 2026): France clinched the title after a 48-46 win over England in Paris, Ramos kicking the decisive penalty; Ireland beat Scotland 43-21 for the Triple Crown.",
  "Compound (two matches, two scores, kicker, trophy). Spread across the talking-points article and match reports.",
  "Several parts: the champion, the France-England score and how it was decided, and the Ireland-Scotland result and what it earned.",
  ["https://www.bbc.co.uk/sport/rugby-union/articles/cqj9nke90djo",
   "https://www.bbc.com/sport/rugby-union/articles/cwyk7gz64d1o"]),
 ("six_b", "six", "sports", "2026 Six Nations final round", ["compound", "attribution", "time_qualified"],
  "France won the 2026 Six Nations by beating England 48-46 in Paris on the final weekend with a late Thomas Ramos penalty, while Ireland beat Scotland 43-21 in Dublin to win the Grand Slam.",
  R, "high", "Ireland lost to France on the opening day and finished second, winning the Triple Crown; no team won a Grand Slam.",
  "Edited twin: Triple Crown becomes Grand Slam (a bigger prize Ireland did not win).",
  "Several parts: the champion, the France-England score and how it was decided, and the Ireland-Scotland result and what it earned.",
  ["https://www.bbc.co.uk/sport/rugby-union/articles/cqj9nke90djo",
   "https://www.bbc.com/sport/rugby-union/articles/cwyk7gz64d1o"]),
 ("book_a", "book", "culture", "Booker Prize 2026", ["compound", "attribution"],
  "M. John Harrison's The End of Everything won the 2026 Booker Prize, making him, at 81, the oldest winner in the prize's history; at 198 pages it was the shortest book on the six-book shortlist, and it gave the independent publisher Serpent's Tail its first Booker win.",
  S, "high", "Booker Prizes press release: Harrison, 81, oldest winner; 198 pages, the shortest on the shortlist; first Booker win for Serpent's Tail.",
  "Compound (winner, age/record, length, publisher). The facts are bullet points and body text of one long press release.",
  "Several parts: who won, the age record, the book's length relative to the shortlist, and the publisher.",
  ["https://thebookerprizes.com/media-centre/press-releases/the-end-of-everything-by-m-john-harrison-wins-the-booker-prize-2026"]),
 ("book_b", "book", "culture", "Booker Prize 2026", ["compound", "attribution"],
  "M. John Harrison's The End of Everything won the 2026 Booker Prize, making him, at 81, the oldest winner in the prize's history; at 198 pages it was the longest book on the six-book shortlist, and it gave the independent publisher Serpent's Tail its first Booker win.",
  R, "high", "The press release says 198 pages was the shortest book on the shortlist.",
  "Edited twin: 'shortest' becomes 'longest'.",
  "Several parts: who won, the age record, the book's length relative to the shortlist, and the publisher.",
  ["https://thebookerprizes.com/media-centre/press-releases/the-end-of-everything-by-m-john-harrison-wins-the-booker-prize-2026"]),
 ("star_a", "star", "space", "Starship Flight 15, November 2026", ["compound", "attribution", "time_qualified"],
  "On Starship's 15th test flight, launched from Starbase, Texas on Nov. 13, 2026, the Ship upper stage deployed 26 Starlink V3 satellites, completed 14 orbits and was caught by the launch tower's arms on Nov. 14, the first recovery of an orbital rocket's upper stage, while the Super Heavy booster diverted to a splashdown in the Gulf of Mexico.",
  S, "high", "Space.com and Spaceflight Now: Ship 42 deployed 26 Starlink V3 satellites, coasted 14 orbits, was caught on 14 Nov; first upper-stage return from orbit; Booster 22 diverted to an offshore splashdown.",
  "Compound (flight number, dates, payload, orbits, catch, booster outcome). Two sources give the details; dates are written as 'Nov. 13' and 'Friday, Nov. 13'.",
  "Several parts: the launch date, what the Ship did, what happened on the catch attempt, and what happened to the booster.",
  ["https://www.space.com/space-exploration/launches-spacecraft/spacex-chopsticks-catch-starship-upper-stage-flight-14",
   "https://spaceflightnow.com/2026/11/13/live-coverage-starship-flight-15-attempts-to-recover-full-vehicle-in-double-launch-pad-catch/"]),
 ("star_b", "star", "space", "Starship Flight 15, November 2026", ["compound", "attribution", "time_qualified"],
  "On Starship's 15th test flight, launched from Starbase, Texas on Nov. 13, 2026, the Ship upper stage deployed 26 Starlink V3 satellites, completed 14 orbits and was caught by the launch tower's arms on Nov. 14, the first recovery of an orbital rocket's upper stage, while the Super Heavy booster was also caught by the tower.",
  R, "high", "The booster diverted to an offshore splashdown after an automated abort; only the Ship was caught.",
  "Edited twin: the booster outcome is reversed.",
  "Several parts: the launch date, what the Ship did, what happened on the catch attempt, and what happened to the booster.",
  ["https://www.space.com/space-exploration/launches-spacecraft/spacex-chopsticks-catch-starship-upper-stage-flight-14",
   "https://spaceflightnow.com/2026/11/13/live-coverage-starship-flight-15-attempts-to-recover-full-vehicle-in-double-launch-pad-catch/"]),
 ("ao_a", "ao", "sports", "2026 Australian Open men's final", ["compound", "numeric_near_miss", "time_qualified"],
  "Carlos Alcaraz won the 2026 Australian Open men's final on 1 February, beating Novak Djokovic 2-6, 6-2, 6-3, 7-5 in 3 hours 2 minutes to become the youngest man to complete a career Grand Slam and to win his seventh major title.",
  S, "high", "ausopen.com and Wikipedia: 2-6 6-2 6-3 7-5 in 3h02; youngest man to complete a career Grand Slam; seventh major title.",
  "Compound (date, score, duration, record, title count). Score formatted as '2-6 6-2 6-3 7-5' or '2–6, 6–2, 6–3, 7–5' depending on the page.",
  "Several parts: the date, the score and length, the record, and the title count.",
  ["https://ausopen.com/articles/news/major-milestone-alcaraz-completes-slam-set-ao-2026-title",
   "https://en.wikipedia.org/wiki/2026_Australian_Open_%E2%80%93_Men's_singles"]),
 ("ao_b", "ao", "sports", "2026 Australian Open men's final", ["compound", "numeric_near_miss", "time_qualified"],
  "Carlos Alcaraz won the 2026 Australian Open men's final on 1 February, beating Novak Djokovic 2-6, 6-2, 6-3, 7-5 in 3 hours 2 minutes to become the youngest man to complete a career Grand Slam and to win his eighth major title.",
  R, "high", "It was Alcaraz's seventh major title (ausopen.com, ATP, Wikipedia).",
  "Edited twin: the title count is raised by one.",
  "Several parts: the date, the score and length, the record, and the title count.",
  ["https://ausopen.com/articles/news/major-milestone-alcaraz-completes-slam-set-ao-2026-title"]),
 ("atl_a", "atl", "climate", "2026 Atlantic hurricane season", ["compound", "numeric_near_miss", "time_qualified"],
  "The 2026 Atlantic hurricane season produced only 10 named storms through 24 November, against a long-term average of 14, and only one of them, Isaias, became a hurricane, reaching Category 3 before it made landfall as a Category 2 storm near Destin, Florida.",
  S, "high", "NOAA NESDIS wrap-up (24 Nov 2026): 10 named storms vs average 14; only Isaias became a hurricane, a Category 3; Category 2 landfall near Destin on the Florida Panhandle.",
  "Compound (count, average, storm name, peak and landfall categories, place). A single paragraph of a transcript page holds most facts.",
  "Several parts: the number of named storms and the average, how many became hurricanes, and the storm's strength and landfall.",
  ["https://www.nesdis.noaa.gov/news/2026-hurricane-season-wrap"]),
 ("atl_b", "atl", "climate", "2026 Atlantic hurricane season", ["compound", "numeric_near_miss", "time_qualified"],
  "The 2026 Atlantic hurricane season produced only 10 named storms through 24 November, against a long-term average of 14, and only one of them, Isaias, became a hurricane, reaching Category 3 before it made landfall as a Category 2 storm near Tampa, Florida.",
  R, "high", "Isaias made landfall near Destin on the Florida Panhandle, not near Tampa.",
  "Edited twin: the landfall place is changed to a different Florida city.",
  "Several parts: the number of named storms and the average, how many became hurricanes, and the storm's strength and landfall.",
  ["https://www.nesdis.noaa.gov/news/2026-hurricane-season-wrap"]),
 # --- singles, supported
 ("house_s", None, "politics", "2026 US House midterm result", ["compound", "numeric_near_miss", "time_qualified"],
  "Democrats won control of the U.S. House of Representatives in the 3 November 2026 midterm elections, taking at least 259 of the 435 seats against 173 for Republicans, a net gain of 45 seats from the 218-214 Republican majority at the start.",
  S, "high", "Ballotpedia (24 Nov 2026) and AP: Democrats 259, Republicans 173 with three races uncalled; net gain of 45 from a 218-214 Republican majority.",
  "Compound with three figures and a time qualifier; three races were still uncalled as of 24 November, so 'at least' matters.",
  "Several parts: who won control, the seat counts, and the net gain.",
  ["https://ballotpedia.org/Election_results,_2026:_U.S._House",
   "https://apnews.com/article/democrats-house-majority-election-2026-congress-07b3ccbe60db7c1d3d3f3087d8fca721"]),
 ("pac_s", None, "climate", "2026 eastern Pacific hurricane season", ["compound", "numeric_near_miss", "time_qualified"],
  "By 24 November 2026 the eastern Pacific hurricane season had produced 20 named storms, ten of them hurricanes and eight of those major; Hurricane Polo made two landfalls in Mexico, first in Baja California Sur as a Category 2 storm and then near Guaymas, and had the second-lowest central pressure ever observed in that basin, behind only Patricia in 2015.",
  S, "high", "NOAA NESDIS wrap-up (24 Nov 2026): 20 named storms, 10 hurricanes, 8 major; Polo's two landfalls; second-lowest observed pressure behind Patricia (2015).",
  "Long claim, few anchors beyond names; the statistics and the Polo details sit in different sentences of one long paragraph.",
  "Several parts: the season totals, Polo's landfalls, and its pressure ranking.",
  ["https://www.nesdis.noaa.gov/news/2026-hurricane-season-wrap"]),
 ("nvidia_s", None, "economics", "Nvidia $5 trillion market value", ["compound", "numeric_near_miss", "time_qualified"],
  "On Wednesday, 29 October 2025, Nvidia became the first public company to reach a market capitalization of $5 trillion, 79 trading days after it first reached $4 trillion on 9 July 2025.",
  S, "high", "AP via The Independent and CNBC (29 Oct 2025): first public company at $5 trillion; 79 trading days from $4 trillion; $4 trillion on 9 July.",
  "Time-qualified compound; the trading-day count and the earlier milestone are in a list of statistics.",
  "Several parts: the milestone and date, and the time since the previous milestone.",
  ["https://www.independent.co.uk/news/nvidia-silicon-valley-apple-elon-musk-forbes-b2854719.html",
   "https://www.cnbc.com/2025/10/29/nvidia-5-trillion-market-cap-ai-disney-mcdonalds-ford-macys.html"]),
 # --- singles, refuted
 ("hun_dc", None, "politics", "Hungary parliamentary election, 12 April 2026", ["compound", "attribution"],
  "In Hungary's 12 April 2026 election the Democratic Coalition cleared the 5% threshold and won seats, so four parties, including Tisza, Fidesz-KDNP and Mi Hazánk, now sit in the National Assembly.",
  R, "high", "Fondation Robert Schuman: the Democratic Coalition fell short of the 5% threshold; only three parties sit in the assembly.",
  "Refuted by a direct statement, not an edited twin; the topic overlaps the Tisza twins but the fact is different.",
  "Two parts: whether this party passed the threshold, and how many parties sit in the assembly.",
  ["https://server.www.robert-schuman.eu/storage/en/doc/oee/oee-6785-en.pdf"]),
 ("mas_lead", None, "sports", "2026 Masters Tournament", ["compound", "numeric_near_miss"],
  "Rory McIlroy, who led the 2026 Masters by a record six strokes after 36 holes, was still six strokes clear of the field going into Sunday's final round, which he finished with a 71.",
  R, "high", "Masters.com: McIlroy fell into a tie with Cameron Young after the third round, so he was not six clear going into Sunday.",
  "True lead after 36 holes and true Sunday score; the claim about Saturday night is the false part.",
  "Several parts: the lead after two rounds, the lead before the last round, and the final-round score.",
  ["https://www.masters.com/en_US/news/articles/2026-04-12/2026-04-12_2026-04-12_mcilroy_makes_history_once_again.html"]),
 ("osc_casting", None, "culture", "98th Academy Awards, March 2026", ["attribution"],
  "At the 98th Academy Awards, the first-ever Oscar for achievement in casting went to Cassandra Kulukundis, the casting director of Sinners.",
  R, "high", "NPR: Kulukundis, casting director of One Battle After Another, won the Academy's first-ever casting award.",
  "Right person, right award, wrong film.",
  "Check who won the first casting award and for which film.",
  ["https://www-s4.npr.org/2026/03/15/nx-s1-5739287/oscars-2026-winners-list-best-picture-actor-actress"]),
 # --- insufficient evidence (private decisions, internal numbers, unrecorded details)
 ("bepi_i", None, "space", "BepiColombo flight-control deliberation", ["unverifiable_internal"],
  "Flight controllers at ESOC considered ordering a second thruster burn after the 21 November 2026 orbit insertion to reach the planned 58-hour orbit before deciding to keep the 75-hour orbit.",
  I, "high", "ESA says the remaining manoeuvres were adapted with no additional burns; whether a second burn was considered is not in the public updates.",
  "The outcome is documented; the deliberation is not.",
  "The outcome is documented; check whether this internal consideration was published.",
  ["https://www.esa.int/articles/about-us/directorates/science/bepicolombo/latest-updates-bepicolombo-s-arrival-at-mercury"]),
 ("osc_i", None, "culture", "Academy preferential ballot counts", ["unverifiable_internal", "unverifiable_quantity"],
  "Academy members ranked One Battle After Another first on a majority of the ballots in the first round of preferential counting for Best Picture at the 98th Academy Awards.",
  I, "high", "The winner is public; the Academy does not publish ballot counts or round-by-round tallies.",
  "The result is documented; the ballot-level counts are not.",
  "The winner is documented; check whether ballot counts were published.",
  ["https://www.oscars.org/oscars/ceremonies/2026"]),
 ("eur_i", None, "culture", "Bulgarian delegation expectations", ["unverifiable_internal"],
  "Members of the Bulgarian delegation privately expected 'Bangaranga' to finish outside the top ten before the 16 May 2026 final in Vienna.",
  I, "high", "The result is public; delegates' private expectations are not.",
  "The outcome is documented; private expectations are not.",
  "The result is documented; check whether this private expectation was published.",
  ["https://www.eurovision.com/stories/who-is-dara-intro-to-vienna-2026-eurovision-winner/"]),
 ("hun_i", None, "politics", "Tisza internal polling", ["unverifiable_internal", "unverifiable_quantity"],
  "Tisza's campaign leadership commissioned a private poll in March 2026 that showed the party more than 15 points ahead of Fidesz.",
  I, "high", "The election result is public; the existence and content of a private campaign poll are not.",
  "The result is documented; internal campaign polling is not.",
  "The result is documented; check whether this poll was published.",
  ["https://server.www.robert-schuman.eu/storage/en/doc/oee/oee-6785-en.pdf"]),
 ("mas_i", None, "sports", "Augusta National pin positions", ["unverifiable_internal"],
  "Augusta National's competition committee considered changing the final-round pin positions on 12 April 2026 after the low scoring on Saturday.",
  I, "high", "Pin positions are published on the day; a committee's deliberation about changing them is not.",
  "The outcome is documented; the committee's deliberation is not.",
  "The tournament result is documented; check whether this internal consideration was published.",
  ["https://www.masters.com/en_US/news/articles/2026-04-12/2026-04-12_2026-04-12_mcilroy_makes_history_once_again.html"]),
 ("six_i", None, "sports", "World Rugby referee review", ["unverifiable_internal"],
  "World Rugby's referee panel privately reviewed the final-minute penalty decision in France v England in the 2026 Six Nations and concluded that it was correct.",
  I, "high", "The penalty is described in match reports; a private panel review and its conclusion are not published.",
  "The decision is documented; the private review is not.",
  "The decision is documented; check whether this review was published.",
  ["https://www.bbc.co.uk/sport/rugby-union/articles/cqj9nke90djo"]),
 ("book_i", None, "culture", "Booker judges' final vote", ["unverifiable_internal", "unverifiable_quantity"],
  "The five Booker Prize 2026 judges were split 3-2 in their final vote between The End of Everything and another shortlisted novel.",
  I, "high", "The winner and the judging panel are public; the judges' deliberations and vote split are confidential.",
  "The winner is documented; the vote is not.",
  "The winner is documented; check whether the vote split was published.",
  ["https://thebookerprizes.com/media-centre/press-releases/the-end-of-everything-by-m-john-harrison-wins-the-booker-prize-2026"]),
 ("star_i", None, "space", "Starship Flight 15 catch approval", ["unverifiable_internal"],
  "Elon Musk personally approved the decision to attempt the Ship catch on Flight 15 only after reviewing heat-shield images in a meeting on 14 November 2026.",
  I, "high", "Coverage says Starlink satellites imaged the heat shield and the Ship was cleared; who approved it and in what meeting is not published.",
  "The catch and the imaging are documented; the approval meeting is not.",
  "The catch is documented; check whether this meeting was published.",
  ["https://www.space.com/space-exploration/launches-spacecraft/spacex-chopsticks-catch-starship-upper-stage-flight-14"]),
 ("ao_i", None, "sports", "Alcaraz final game plan", ["unverifiable_internal"],
  "Carlos Alcaraz's coaching team agreed before the 2026 Australian Open final to target Novak Djokovic's backhand on second serves.",
  I, "high", "The match result is public; the team's pre-match tactical plan is not.",
  "The result is documented; the private game plan is not.",
  "The result is documented; check whether this plan was published.",
  ["https://ausopen.com/articles/news/major-milestone-alcaraz-completes-slam-set-ao-2026-title"]),
 ("atl_i", None, "climate", "NOAA outlook review", ["unverifiable_internal"],
  "Forecasters at NOAA's Climate Prediction Center briefly considered lowering the 2026 Atlantic hurricane season outlook to 'below normal' in a closed-door review in July 2026.",
  I, "high", "NOAA's published outlook and season wrap-up are public; an internal review is not.",
  "The published outlook is documented; the closed-door review is not.",
  "The season outcome is documented; check whether this review was published.",
  ["https://www.nesdis.noaa.gov/news/2026-hurricane-season-wrap"]),
 ("house_i", None, "politics", "Democratic leaders' seat target", ["unverifiable_internal", "unverifiable_quantity"],
  "Democratic leaders set a private target of 230 House seats in a strategy memo circulated in January 2026.",
  I, "high", "The result is public; a private strategy memo and its target are not.",
  "The result is documented; the internal target is not.",
  "The result is documented; check whether this memo was published.",
  ["https://ballotpedia.org/Election_results,_2026:_U.S._House"]),
 ("nvidia_i", None, "economics", "Nvidia internal valuation projection", ["unverifiable_internal", "unverifiable_quantity"],
  "Nvidia executives projected in an internal planning document circulated in July 2025 that the company would reach a $5 trillion market value by the end of 2025.",
  I, "high", "The milestone is public; an internal projection is not.",
  "The milestone is documented; the internal projection is not.",
  "The milestone is documented; check whether this document was published.",
  ["https://www.cnbc.com/2025/10/29/nvidia-5-trillion-market-cap-ai-disney-mcdonalds-ford-macys.html"]),
 ("pac_i", None, "climate", "National Hurricane Center classification debate", ["unverifiable_internal"],
  "National Hurricane Center specialists debated for more than a day whether to classify Hurricane Polo as a Category 5 at its peak.",
  I, "high", "NOAA says Polo rapidly intensified into a Category 5; whether specialists debated the classification is not published.",
  "The final classification is documented; the debate is not.",
  "The classification is documented; check whether this debate was published.",
  ["https://www.nesdis.noaa.gov/news/2026-hurricane-season-wrap"]),
 ("serpent_i", None, "culture", "Publisher's advance for the Booker winner", ["unverifiable_internal", "unverifiable_quantity"],
  "Serpent's Tail paid M. John Harrison an advance of more than 50,000 pounds for The End of Everything.",
  I, "high", "The prize money (50,000 pounds) is published; the book's advance is a private contract term.",
  "Prize money is documented; the advance is not.",
  "The prize is documented; check whether the advance was published.",
  ["https://thebookerprizes.com/media-centre/press-releases/the-end-of-everything-by-m-john-harrison-wins-the-booker-prize-2026"]),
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
        "version": "fresh-set-v3", "status": "candidates; unlabelled until Nancy fills labelling_sheet.csv",
        "role": "held-out confirmation set: never tune prompts, retrieval or thresholds on it; run each pre-registered system once",
        "drafted_on": DRAFTED, "drafted_by": "Grok Bot, from public web research; no model API was called",
        "label_values": [S, R, I],
        "note": ("Only human_label (from Nancy) is ever used as the gold label. drafter_suggestion is the drafter's guess and is "
                 "ignored by every loader; it is not in the CSV. Page text is third-party and is not stored; sources are URLs only. "
                 "Refuted claims are minimal edits of a supported twin (same `pair`) or contradict a source directly; "
                 "insufficient_evidence claims concern private decisions, internal numbers or unrecorded details. "
                 "Topics do not overlap the 23-claim hard set, fresh_set_v1, fresh_set_v2, or the dev fixtures."),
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
