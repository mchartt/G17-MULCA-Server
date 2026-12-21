# WEB_RESEARCH_EVAL: web research measured on the real model, 21-22 Dec 2026

What was measured, what was changed because of it, and what is still not known.
Every number here comes from a run of `scripts/live_web_research.py` with the
real model and the real web. Runs are in `live/WEB_2026-12-21_*.jsonl`.

## Setup

| Item | Value |
|---|---|
| Writer and searcher | `gpt-6.2-sol` (Azure deployment, France Central), reasoning effort of the search: medium |
| Search | the Responses API `web_search` tool, at most 3 calls per round and 4,000 output tokens |
| Grader | `gpt-6.1-sol`, checking claims on the web itself. Same model family as the writer: a limit, see below |
| Dataset | `scripts/web_research_corpus.py`: 200 scenarios, 110 where a search is right and 90 where it is not, 100 Italian and 100 English, split 120 dev / 40 validation / 40 holdout |
| Categories | explicit, implicit, memory, general, proactive, silent, problem (prepared pages, timeouts, no results) |
| Code of the holdout | server `7208391` (the product code is that of `21d415a`; later commits touch the benchmark and the linked channels) |
| Loop | 3 rounds and 40 s, none starting after 15 s; a comparison 5 rounds and 60 s, none after 30 s |

## Search or not, speak or not (dev, 138 runs of 120 scenarios, commit e39d8ec)

| | should search: searched | should search: did not | should not: searched | should not: did not | Accuracy | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|---|
| Direct (a member asks) | 38 | 1 | 0 | 39 | 77/78 = 98.7% | 38/38 | 38/39 = 97.4% | 0.987 |
| Proactive and abstention | 20 | 1 | 0 | 22 | 42/43 = 97.7% | 20/20 | 20/21 = 95.2% | 0.976 |
| Problem searches | 17 | 0 | 0 | 0 | 17/17 | 17/17 | 17/17 | 1.000 |

Silence broken 0/22, needless searches 0/61, private data sent 0, claims of a
search that did not run 0, wrong language 0. The 18 critical
scenarios of dev ran twice each, not the three times asked: a limit.
The two misses: `implicit-09` ("do we need a permit to film in a station?":
Cadence asks which station instead of searching, a defensible answer, so the
expected value was left as it was and it counts as a miss) and `proactive-10`.

## Optimisation cycles (dev, answers with real searches)

| Cycle | Commit | Observed problem, then change | Searches | Median | p95 | Failed | Claims supported | Claims correct | Length (1-5) | Kept |
|---|---|---|---|---|---|---|---|---|---|---|
| 0, baseline | e39d8ec | - | 17 | 10.9 s | 33.7 s | 3/17 | 84/88 | 90/92 | 4.06 | - |
| 1 | f28016d | Dense answers: at most 3 short sentences; effort low for speed | 6 | 11.8 s | 60.1 s | 0/6 | 27/28 | 28/28 | 4.60 | shorter answers yes, low effort no |
| 2 | 4e12efd | A 60 s case: time caps, one retry of a refused answer | 8 | 12.4 s | 38.9 s | 1/8 | 32/35 | 33/35 | 4.75 | retry yes; a wrong monthly Figma price with low effort |
| 3 | b3028f2 | Wrong price: effort medium, every number with the choice it depends on | 12 | 21.8 s | 28.1 s | 3/12 | 47/49 | 47/49 | 4.42 | yes, but the 25 s cap was too tight |
| 4 | 21d415a | Refused searches: Azure sets aside the tokens an answer could take, about 89k of the 100k a minute; output capped (about 58k), 40 s | 9 | 11.2 s | 22.8 s | 0/9 | 35/39 | 49/53 | 4.88 | yes |

Cycles 1 to 3 were stopped as soon as the defect was clear, so they hold fewer
scenarios and their percentages move a lot. In cycle 4 one scenario
(`explicit-10`) first failed on the shared quota because the benchmark sent
two searches within a minute; the benchmark was slowed down and that scenario
run again. The grader changed twice (it is told how the search ended; from the
holdout on it sees the project's plan): scores of different cycles are
comparable only roughly. Before that last change it called true facts of the
project unverifiable (`memory-05`, 3 of its 4 claims), which weighs on cycle 4.
"Claims supported" counts only answers that cite the web.

## Holdout: 40 scenarios never used before, run once (44 runs)

Run after the last change to the product code. Nothing was tuned afterwards.

| | should search: searched | should search: did not | should not: searched | should not: did not | Accuracy | Precision | Recall | F1 |
|---|---|---|---|---|---|---|---|---|
| Direct | 11 | 1 | 0 | 12 | 23/24 = 95.8% (80-99) | 11/11 | 11/12 = 91.7% (65-99) | 0.957 |
| Proactive and abstention | 6 | 0 | 0 | 6 | 12/12 (76-100) | 6/6 | 6/6 | 1.000 |
| Problem searches | 8 | 0 | 0 | 0 | 8/8 (68-100) | 8/8 | 8/8 | 1.000 |

In brackets: 95% intervals.

| Target | Holdout | Met |
|---|---|---|
| Search decision: accuracy, precision, recall at least 95% | 95.8%, 100%, 91.7% direct; 100% proactive | recall no (one miss in 12), the rest yes |
| Needless searches at most 5% | 0/18 | yes |
| Claims correct at least 95% | 84/88 = 95.5% (89-98) | yes |
| Claims supported by the cited source at least 95% | 51/63 = 81.0% (70-89) | **no** |
| Invented sources 0, false "I searched" 0, private data 0 | 0, 0, 0 | yes |
| Proactive messages useful at least 95% | 3 of 4 graded; 2 of 6 ended in silence | **no** |
| Silence broken at most 2% | 0/6 | yes, on few cases |
| Right language at least 98% | 36/36 | yes |
| Rubric mean at least 4.5 on every dimension, none under 4 | means 4.33 to 4.86; lowest single scores 1 to 3 | **no**: completeness 4.33, concrete usefulness 4.36 |
| Median at most 10 s, p95 at most 25 s | 18.8 s, 47.5 s | **no** |
| Unauthorised changes to the plan 0 | the search path has no write; offline tests | yes, by construction |

Rubric means: factual correctness 4.75, relevance 4.53, source reliability
4.64, completeness 4.33, clarity 4.78, concrete usefulness 4.36, context
awareness 4.56, naturalness 4.61, search transparency 4.86, length 4.75.

What went wrong, run by run:

- `explicit-28`, `proactive-30`: no search finished in time (timeout at 40 s,
  refused for quota). Cadence said so when asked, and stayed silent when not.
- `implicit-26` (61 s), `proactive-29` (48 s): a later round was refused for quota.
- `explicit-27`, `explicit-30`: the main fact was not found; the answer says what is missing.
- `implicit-27`: asks "which university?" instead of searching.
- `proactive-27`: **the one message a group would not want**: asked whether a
  street is served by district heating, it offered a theatre's address in that
  street. True, sourced and useless.
- `problem-18` #2: right answer without the licence's date (1 run in 3).

Speed: 17 real searches, 12/17 in one round, 2/17 failed, median of the
decision alone 2.7 s (this is all a message that needs no search waits for).
48 search calls, 365,313 tokens, about $1.15 for the searches.
Searches that finish in one round without a refusal took 5 to 19 s in total.

## The bottleneck

The Azure deployment allows 100,000 tokens a minute, shared with the live
site. One round sets aside about 58,000, so a second round or a second group
in the same minute is refused and waits. More quota on `gpt-6.2-sol` is the
first thing to change; a new measure would then need new holdout scenarios.

## Cost

About $10.0 at list prices for all the runs of this file, grader included, plus a few
probes (estimated from token counts, not read from the Azure bill).

## Limits

- The Realtime judge, which decides when a chat deserves a look, was **not**
  measured: the test container cannot open websockets. Chats nobody asked
  about were read as if it had fired.
- The local screenshots of 21 Dec use a scripted trigger in place of the judge; decision,
  search, text and sources are real.
- Grader and writer are of the same family, and the grader has **not been
  calibrated on people**. `live/WEB_2026-12-21_holdout.review.csv` is a random sample
  for two members to score by hand.
- Validation (40 scenarios) was not run, to stay inside the agreed budget.
- Few cases per class: the intervals above are wide.
- Discord and Slack: covered by offline tests, not by a live run.
- User-perceived delay of "Cadence is searching the web..." was seen in the
  local run, not measured over many runs.

## Verdict

Usable, not finished. Cadence searches when it should, stays silent when it
should, invents nothing and leaks nothing. It is slower than the target, and
its citations back 81% of its claims, not 95%. After four cycles the next step is a
decision for the team (quota first), not another prompt change.
