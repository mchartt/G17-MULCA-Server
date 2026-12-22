# Nuances, whole chats and spoken lines (22 December 2026)

Every number comes from runs with the real writer model (`gpt-6.2-sol`) and,
for spoken lines, `gpt-6-luna`. The chats and the spoken lines were written by
us for the test: they are simulated conversations, not a user study.

| What | Result |
|---|---|
| Short cases, dev (46), last run | 46/46 (one line of the CS2 prompt was added later); the first three runs gave 45/46 |
| Short cases, dev with 5 more on small talk (51), after the live finding | 51/51 in one complete run; two more runs had no wrong answer, but 3 calls hit the Azure rate limit and were not measured |
| Short cases, holdout (36), run once | **35/36** |
| Whole chats (4 chats, 91 lines), before R14 and R15 | 5 messages posted, 3 of them unwanted |
| Whole chats, final rules | 3 messages posted, all where they help; 0 unwanted |
| Spoken lines (40, half with errors) | 39/40 right, median 0.95–0.98 s, p95 1.17–1.44 s |

- **Found live, not by the cases:** on the published site, right after two
  answers of Cadence, "ahah che ridere la lezione di ieri" got "Cos'è successo
  di così divertente?". The check that silences small talk let every answer
  with a question mark through. Fixed in `plan_writer._may_ask_back`, and the
  sentence is now a dev case. The holdout was not run again.
- **The holdout miss:** `h-group`, a question to the group after an answer of
  Cadence. It should stay silent and answered. Left as it is: changing the
  prompt after seeing the holdout would make the number worthless.
- **Whole chats** are a worst case: the script fires every strategy at every
  line, while in the product a judge fires them. All four were
  replayed with the final rules, the two busy ones twice. These chats were used to tune the rules: they are not a holdout.
- **Spoken lines** were also used to tune the prompt. The slowest took 1.56 s;
  a reader waits 1 s at most and then takes the raw line.

## Not measured

- The Realtime judge that fires the strategies: its WebSocket cannot be
  reached from the test container.
- Discord and Slack live, and real voices in a real call.
- How real groups perceive the interventions: that is for 13 January.

## Repeat it

```
python scripts/live_nuance_corpus.py dev out.jsonl
python scripts/live_long_chat.py out.jsonl
```

The nuance corpus costs about $0.12 a run.
