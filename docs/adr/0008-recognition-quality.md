# 0008 — Accept detections only at a measured quality level

- **Status:** Proposed
- **Proposed on:** 10/12/2026
- **Owner:** David Fernández — [DavidFernandezUD](https://github.com/DavidFernandezUD)
- **Issue:** [#25](https://github.com/elenaatorralbo/txori-kantua/issues/25)
- **Accepted on:** — (to agree in the Sprint 3 review)

## Context

The station shows bird names to visitors and stores them as observations. A
wrong name is worse than a missing one: it teaches something false and
pollutes the data. The confidence threshold of #17 was chosen on five
recordings without negatives. #25 asks for a quality criterion that the team
agrees on and that is evaluated, not assumed.

Known for certain: BirdNET scores are not probabilities, and recording at the
station to build a test set is not allowed (privacy.md). The corpus is
therefore public recordings with weak labels plus negatives without voices
([recognition-quality.md](../recognition-quality.md)).

## Decision

**A threshold and filter configuration may be used on the station only if,
on the labelled corpus of #25, it meets all three parts below. Among those
that do, the lowest threshold is used.**

| Part | Required | Why |
|---|---|---|
| False alarms: negative windows with any bird event | ≤ 2 % | A visitor standing by a silent or noisy station must not be shown birds |
| Window precision before the listening review | ≥ 80 % | At least four of five names shown are the labelled bird; the review can only raise it |
| Bird recordings where their species is found at least once | ≥ 80 % | The station must actually name common local birds |

Window recall is reported but has no minimum: with weak labels it is a lower
bound and would penalise recordings with pauses.

Applied on 10/12/2026: threshold 0.6 with the Bizkaia allowlist
(`bizkaia-2026-12-10`) meets all three parts with FP32 and INT8. At 0.5 the
false-alarm part failed (3/70, white noise).

## Alternatives considered

| Alternative | For | Against | Why it is not chosen now |
|---|---|---|---|
| Keep 0.5 from #17 | Higher recall | Fails the false-alarm part on noise | The measurement says no |
| Maximise F1 | One number | Treats a wrong name like a missed bird; F1 peaks at 0.2–0.3, where precision is 86–89 % and false alarms 3/70 | Wrong names cost more for visitors |
| Per-species thresholds now | Could rescue weak species | One or two recordings per species; overfits | Revisit with more examples |
| Precision ≥ 95 % | Fewer wrong names | Leaves almost no margin for the station's noisier sound | Too tight before Pi data |

## Consequences

- The threshold moves from 0.5 to 0.6: about 5 points less window recall.
- Any change of model, sensitivity, allowlist or threshold reruns
  `python -m txori_kantua.audio.quality` and must still meet the criterion.
- Known errors (blackbird not recognised, hiss near the threshold) are
  documented and shape the final demonstration (#31).

## Review criteria

- Station measurements with the real microphone show false alarms on quiet
  or noisy periods above 2 % of windows.
- The listening review shows precision after review below 80 %.
- A larger corpus (≥ 3 recordings per species) changes the lowest passing
  threshold.

## Evidence

- [evidence/2026-12-10-issue-25-quality.md](../evidence/2026-12-10-issue-25-quality.md):
  full report (FP32), with INT8 summary. Off the Pi; to be rerun on the Pi,
  whose ARM CPU may give slightly different scores.
- Pending: team agreement; listening review of three detections; station
  noise measurement on the Pi.
