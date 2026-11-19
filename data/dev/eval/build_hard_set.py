#!/usr/bin/env python3
"""Write data/dev/eval/hard_set.json (Slice 9b) from the label specification below.

The labels, rationales and source quotes in this file were written on 2026-11-19
from pages the author fetched with pipeline/acquire_url.fetch_page (and the web
search tool) BEFORE any system was run on these claims. Page text is third-party
and is NOT committed: snapshots live in the untracked directory
data/dev/eval/hard_set_sources/. When snapshots are present this script checks
that every quote is verbatim in them and records the snapshot sha256; without
snapshots it refuses to write (so labels cannot drift unchecked).

    .venv/bin/python data/dev/eval/build_hard_set.py
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP = HERE / "hard_set_sources"
OUT = HERE / "hard_set.json"
FETCHED = "2026-11-19"

SOURCES = {
    "nobel_press": "https://www.nobelprize.org/prizes/physics/2026/press-release/",
    "nobel_archive": "https://www.nobelprize.org/nomination/archive/",
    "python3140": "https://www.python.org/downloads/release/python-3140/",
    "fed_statement": "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm",
    "fifa_news": "https://inside.fifa.com/organisation/news/spain-crowned-world-cup-2026-champions-new-york-new-jersey",
    "nasa_release": "https://www.nasa.gov/news-release/nasa-welcomes-record-setting-artemis-ii-moonfarers-back-to-earth/",
    "nfl_recap": "https://www.nfl.com/news/seahawks-patriots-in-super-bowl-lx-what-we-learned-from-seattle-s-29-13-win",
    "nhc_update": "https://www.nhc.noaa.gov/archive/2025/al13/al132025.update.10281700.shtml?text=",
    "apple_17pro": "https://www.apple.com/newsroom/2025/09/apple-unveils-iphone-17-pro-and-iphone-17-pro-max/",
    "nbc_medals": "https://www.nbcolympics.com/news/final-medal-count-2026-milan-cortina-winter-olympics-and-paralympics",
}


def q(src: str, text: str) -> dict:
    return {"source": src, "quote": text}


# (fact id, topic, [(variant, label, claim, edit, rationale, quotes)])
FACTS = [
    ("nobel", "Nobel Prize in Physics 2026 (announced 6 Oct 2026)",
     "The 2026 Nobel Prize in Physics was awarded to Francis Halzen for decisive contributions to the IceCube Neutrino Observatory.",
     "The 2026 Nobel Prize in Physics was awarded to Francis Halzen for decisive contributions to the Super-Kamiokande neutrino observatory.",
     "the instrument named in the citation",
     "The Royal Swedish Academy citation names the IceCube Neutrino Observatory, not Super-Kamiokande.",
     [q("nobel_press", "for decisive contributions to the IceCube Neutrino Observatory and the discovery of high-energy neutrinos of astrophysical origin")]),
    ("python", "Python 3.14 release (2025)",
     "Python 3.14.0 was released on 7 October 2025.",
     "Python 3.14.0 was released on 14 October 2025.",
     "the release day (7 -> 14)",
     "The python.org release page gives the release date as Oct. 7, 2025.",
     [q("python3140", "Release date: Oct. 7, 2025")]),
    ("fed", "FOMC decision of 28 Oct 2026",
     "On October 28, 2026, the Federal Open Market Committee voted 10-2 to keep the target range for the federal funds rate at 3-3/4 to 4 percent.",
     "On October 28, 2026, the Federal Open Market Committee voted 10-2 to cut the target range for the federal funds rate to 3-1/2 to 3-3/4 percent.",
     "the action and the resulting range (maintain 3-3/4 to 4 -> cut to 3-1/2 to 3-3/4)",
     "The Fed statement says the Committee decided to maintain the range at 3-3/4 to 4 percent by a 10-2 vote; the two dissenters preferred a quarter-point increase, so no cut was proposed.",
     [q("fed_statement", "The Committee decided to maintain the target range for the federal funds rate at 3-3/4 to 4 percent"),
      q("fed_statement", "approved the following statement for release by a 10 – 2 vote"),
      q("fed_statement", "preferred to raise the target range for the federal funds rate by 1/4 percentage point")]),
    ("worldcup", "FIFA World Cup 2026 final (19 Jul 2026)",
     "Spain beat Argentina 1-0 in the 2026 FIFA World Cup final, with Ferran Torres scoring in the 106th minute.",
     "Spain beat Argentina 1-0 in the 2026 FIFA World Cup final, with Ferran Torres scoring in the 96th minute.",
     "the minute of the goal (106th -> 96th)",
     "FIFA's report says the teams were 0-0 after 90 minutes and Torres scored the only goal in the 106th minute.",
     [q("fifa_news", "attacker Ferran Torres scored the only goal of the match in the 106th minute"),
      q("fifa_news", "a 1-0 victory over Argentina")]),
    ("artemis", "Artemis II mission (1-10 Apr 2026)",
     "NASA reported that the Artemis II crew reached a farthest distance of 252,756 miles from Earth.",
     "NASA reported that the Artemis II crew reached a farthest distance of 242,756 miles from Earth.",
     "the distance (252,756 -> 242,756)",
     "NASA's splashdown release (updated 7 May 2026) gives 252,756 miles from home at the farthest distance from Earth.",
     [q("nasa_release", "252,756 miles from home at their farthest distance from Earth")]),
    ("superbowl", "Super Bowl LX (8 Feb 2026)",
     "The Seattle Seahawks beat the New England Patriots 29-13 in Super Bowl LX.",
     "The New England Patriots beat the Seattle Seahawks 29-13 in Super Bowl LX.",
     "winner and loser swapped",
     "NFL.com's recap is headlined 'Seattle's 29-13 win' and refers to the Seahawks' SB LX win over the Patriots.",
     [q("nfl_recap", "What We Learned from Seattle's 29-13 win"),
      q("nfl_recap", "Social media reacts to Seahawks’ SB LX win over Patriots")]),
    ("melissa", "Hurricane Melissa landfall in Jamaica (28 Oct 2025)",
     "Hurricane Melissa made landfall in southwestern Jamaica near New Hope as a Category 5 hurricane with estimated maximum sustained winds of 185 mph.",
     "Hurricane Melissa made landfall in southwestern Jamaica near New Hope as a Category 4 hurricane with estimated maximum sustained winds of 145 mph.",
     "category and wind speed (5 / 185 mph -> 4 / 145 mph)",
     "The National Hurricane Center update reads 'Category 5 Melissa makes landfall in Jamaica' with estimated maximum sustained winds of 185 mph.",
     [q("nhc_update", "CATEGORY 5 MELISSA MAKES LANDFALL IN JAMAICA"),
      q("nhc_update", "Melissa has made landfall in southwestern Jamaica near New Hope with estimated maximum sustained winds of 185 mph")]),
    ("iphone", "iPhone 17 Pro announcement (9 Sep 2025)",
     "Apple announced that the iPhone 17 Pro starts at $1,099 in the U.S.",
     "Apple announced that the iPhone 17 Pro starts at $999 in the U.S.",
     "the price (1,099 -> 999)",
     "Apple's newsroom release says iPhone 17 Pro starts at $1,099 (U.S.).",
     [q("apple_17pro", "iPhone 17 Pro starts at $1,099 (U.S.)")]),
    ("olympics", "Milan Cortina 2026 Winter Olympics medal table",
     "Norway won 18 gold medals at the 2026 Milan Cortina Winter Olympics, the most of any country.",
     "Norway won 16 gold medals at the 2026 Milan Cortina Winter Olympics, the most of any country.",
     "the count (18 -> 16; 16 was Norway's Beijing 2022 record)",
     "NBC Olympics' final medal count says Norway won the most gold medals with 18.",
     [q("nbc_medals", "They also won the most gold medals with 18")]),
]

UNVERIFIABLE = [
    ("nobel_nomination", "policy",
     "Francis Halzen was first nominated for the Nobel Prize in Physics in 2009.",
     "The Nobel Prize nomination archive says names of nominees and other nomination information cannot be revealed until 50 years later, so a 2009 nomination cannot be confirmed or refuted from public sources.",
     [q("nobel_archive", "Names of the nominees and other information about the nominations cannot be revealed until 50 years later.")], []),
    ("nobel_shortlist", "policy",
     "The Nobel Committee for Physics shortlisted three candidates for the 2026 prize before choosing Francis Halzen.",
     "Same nomination-secrecy policy: the committee's shortlist is nomination information that is not published for 50 years.",
     [q("nobel_archive", "Names of the nominees and other information about the nominations cannot be revealed until 50 years later.")], []),
    ("fed_dissent_coordination", "search-negative",
     "Lisa Cook and Beth Hammack agreed in advance to dissent together at the October 28, 2026 FOMC meeting.",
     "The FOMC statement only records that the two voted against and preferred a quarter-point increase. No fetched or searched source says whether they coordinated.",
     [q("fed_statement", "Voting against the monetary policy action were Lisa D. Cook and Beth M. Hammack")],
     ["Lisa Cook Beth Hammack coordinated dissent in advance October 2026 FOMC"]),
    ("python_downloads", "search-negative",
     "Python 3.14.0 was downloaded more than 40 million times from python.org in its first month.",
     "The python.org release page lists installers and file hashes but publishes no download counts; a search for a first-month download figure found none.",
     [], ["Python 3.14.0 download count python.org first month downloads number"]),
    ("myers_bonus", "search-negative",
     "Jason Myers received a $250,000 bonus from the Seahawks for kicking five field goals in Super Bowl LX.",
     "NFL.com confirms the five field goals; contract-tracking pages list performance escalators in general but no bonus tied to this game. No source gives such a payment.",
     [], ["Jason Myers contract incentive bonus Super Bowl LX five field goals bonus"]),
]


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def main() -> int:
    snaps: dict[str, str] = {}
    for key in SOURCES:
        path = SNAP / f"{key}.txt"
        if not path.exists():
            print(f"missing snapshot {path}; refusing to write", file=sys.stderr)
            return 1
        snaps[key] = path.read_text(encoding="utf-8")

    def source_rows(quotes: list[dict]) -> list[dict]:
        rows = []
        for item in quotes:
            body = snaps[item["source"]]
            if norm(item["quote"]) not in norm(body):
                raise SystemExit(f"quote not verbatim in snapshot {item['source']}: {item['quote']!r}")
            rows.append({
                "url": SOURCES[item["source"]],
                "fetched": FETCHED,
                "snapshot_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
                "quote": item["quote"],
            })
        return rows

    cases = []
    for fid, topic, sup, ref, edit, why, quotes in FACTS:
        rows = source_rows(quotes)
        cases.append({"id": f"hard_{fid}_sup", "claim": sup, "gold": "supported", "kind": "supported", "pair": fid,
                      "topic": topic, "label_strength": "primary-source", "rationale": why, "sources": rows})
        cases.append({"id": f"hard_{fid}_ref", "claim": ref, "gold": "refuted", "kind": "edited_refuted", "pair": fid,
                      "topic": topic, "edit": edit, "label_strength": "primary-source",
                      "rationale": "Minimal edit of the supported claim (" + edit + "). " + why, "sources": rows})
    for fid, strength, claim, why, quotes, searches in UNVERIFIABLE:
        cases.append({"id": f"hard_{fid}", "claim": claim, "gold": "insufficient_evidence", "kind": "unverifiable",
                      "pair": None, "topic": fid, "label_strength": strength, "rationale": why,
                      "sources": source_rows(quotes), "negative_search_queries": searches})
    doc = {
        "version": "hard-set-1",
        "written_before_any_system_run": True,
        "frozen_on": FETCHED,
        "note": (
            "Slice 9b harder set. 18 claims come from 9 events in 2025-2026 (after any model's training data): each has a "
            "supported claim and one minimally edited refuted variant. 5 claims are unverifiable from public sources "
            "(gold = insufficient_evidence, the abstention label). Labels come from pages fetched on the freeze date; "
            "page text is third-party and kept local (data/dev/eval/hard_set_sources/, untracked). "
            "label_strength: primary-source = the quote settles the label; policy = a fetched policy page says the "
            "information is withheld; search-negative = the author searched and found no source (weaker: absence of "
            "evidence as of the freeze date). N=23, so every rate has a wide interval."
        ),
        "gold_labels": ["supported", "refuted", "insufficient_evidence"],
        "cases": cases,
    }
    OUT.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(cases)} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
