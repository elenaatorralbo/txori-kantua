# Recognition quality and false positives

Issue [#25](https://github.com/elenaatorralbo/txori-kantua/issues/25). This
page measures how well the station's recognition path (BirdNET V2.4 →
seasonal filter of #17 → detection events) does on a labelled corpus. It
states every denominator and every known error. It does **not** claim an
accuracy that was not measured: the station's own microphone, place and noise
are not in this corpus (see [Limitations](#limitations)).

> **Status:** evaluated off the Pi on 10/12/2026. The same model files and
> code run on the Pi, but its ARM CPU may give slightly different scores:
> rerun the report there to confirm. The quality
> criterion is **proposed** in [ADR 0008](adr/0008-recognition-quality.md)
> and needs the team's agreement. The listening review of the three
> disagreeing detections is pending.

## The labelled corpus

[`src/txori_kantua/audio/quality_corpus.json`](../src/txori_kantua/audio/quality_corpus.json)
lists every file with author, licence, SHA-256 and the reason it was chosen.
The audio is never committed: it is downloaded on demand, verified and decoded
in memory, like the benchmark corpus of #8 (which it includes).

| Part | Files | 3 s windows | Labels |
|---|---|---|---|
| Bird recordings (Xeno-canto via Wikimedia Commons, CC BY-SA) | 17 recordings of 16 species common in Bizkaia, two of them blackbirds | 221 | The recording's foreground species |
| Recordings without birds or voices (Commons: rain on a window, a roof and in a garden, rain and thunder, a locomotive starting) | 5 | 55 | `none` |
| Generated negatives (silence, white, pink and brown noise, 50 Hz hum, 1 kHz tone) | 6 generators | 15 | `none` |

Selection rules: Western European songs and calls, playback not used,
licences without NC/ND terms, and **no recording whose description mentions
voices, passers-by or neighbours**, so that no conversation enters the corpus
(privacy.md). Every bird species of the corpus is in the Bizkaia allowlist
for every month, so a miss is the model's, not the filter's.

**Label policy (weak labels).** Each window of a bird recording carries the
recording's species, but the bird may be silent in some windows. Window
recall is therefore a lower bound, and a detection of another species in a
bird recording may be a real bird in the background. Those detections are
listed for a listening review instead of being silently counted as correct.

## How it is measured

```bash
python -m txori_kantua.audio.quality --model-dir /opt/txori-kantua/models/birdnet-v2.4 \
  [--precision int8] [--review review.csv] > docs/evidence/YYYY-MM-DD-issue-25-quality.md
```

Each window goes through the station's own path: 16-bit PCM → `Inference`
(candidate floor 0.1, at most 10 species) → filter → validated v1 events. A
"prediction" is a (window, species) pair with an event at or above the
threshold.

| Measure | Definition | Denominator |
|---|---|---|
| Precision | Predictions of the window's labelled species / all predictions | Predictions |
| Window recall | Labelled bird windows whose species is predicted / labelled bird windows | 221 |
| False alarm rate | Negative windows with any prediction / negative windows | 70 |
| Recordings found | Bird recordings with their species predicted in at least one window | 17 |
| Confusion matrix | True label × top-1 prediction per window | 291 windows |

## Results

Laptop (Ryzen 7 5800X, Debian 12, Python 3.11.2, `ai-edge-litert` 2.4.1), commit of this branch,
Bizkaia filter, observation dates in May. Full report with per-species table,
matrix and sweep: [evidence/2026-12-10-issue-25-quality.md](evidence/2026-12-10-issue-25-quality.md).

### Threshold sweep (FP32, with the seasonal filter)

| Threshold | Precision | Window recall | False alarms | Recordings found | Precision without the filter |
|---|---|---|---|---|---|
| 0.30 | 88.8 % (143/161) | 64.7 % (143/221) | 3/70 | 15/17 | 77.7 % (143/184) |
| 0.40 | 91.8 % (134/146) | 60.6 % (134/221) | 3/70 | 15/17 | 84.3 % (134/159) |
| 0.50 | 92.0 % (127/138) | 57.5 % (127/221) | 3/70 | 15/17 | 85.8 % (127/148) |
| **0.60** | **97.5 % (116/119)** | **52.5 % (116/221)** | **0/70** | **15/17** | 92.1 % (116/126) |
| 0.70 | 98.2 % (109/111) | 49.3 % (109/221) | 0/70 | 15/17 | 95.6 % (109/114) |
| 0.80 | 99.0 % (101/102) | 45.7 % (101/221) | 0/70 | 15/17 | 98.1 % (101/103) |
| 0.90 | 100.0 % (86/86) | 38.9 % (86/221) | 0/70 | 13/17 | 98.9 % (86/87) |

The seasonal filter of #17 raises precision at every threshold (85.8 % →
92.0 % at 0.5) by removing species that cannot occur here.

### Threshold decision

**The station threshold is raised from 0.5 to 0.6** in
[`filters/bizkaia.json`](../src/txori_kantua/audio/filters/bizkaia.json)
(revision `bizkaia-2026-12-10`, rationale written in the file). 0.6 is the
lowest threshold that meets the whole criterion. At 0.5, generated white
noise at −30 dBFS was reported as *Dryobates minor* (lesser spotted
woodpecker) with scores 0.51–0.57, in 3 of 70 negative windows. The price is
5 points of window recall (57.5 % → 52.5 %). No per-species threshold is set:
the one candidate (the blackbird, below) is not helped by any threshold.

### The criterion at the station setting (threshold 0.6)

| Part (ADR 0008) | Required | FP32 | INT8 |
|---|---|---|---|
| False alarms on negative windows | ≤ 2 % | **0.0 %** (0/70) | **0.0 %** (0/70) |
| Window precision, before review | ≥ 80 % | **97.5 %** (116/119) | **96.7 %** (117/121) |
| Bird recordings where their species is found | ≥ 80 % | **88.2 %** (15/17) | **88.2 %** (15/17) |
| Window recall (reported, no minimum) | — | 52.5 % (116/221) | 52.9 % (117/221) |

Both precisions meet the proposed criterion, so the choice of precision in
#8 (speed and memory on the Pi) does not change recognition quality here.

### Per species (FP32, threshold 0.6)

Recall here is a lower bound (weak labels). From the evidence report:

| Species | Windows | Found | Notes |
|---|---|---|---|
| *Serinus serinus* | 21 | 21 | Continuous song, every window |
| *Parus major* | 19 | 17 | |
| *Pica pica* | 18 | 15 | Calls |
| *Fringilla coelebs* | 16 | 11 | Also predicted once in the wood pigeon recording (review pending) |
| *Columba palumbus* | 20 | 10 | Song has long pauses |
| *Turdus philomelos* | 18 | 10 | |
| *Erithacus rubecula* | 15 | 5 | |
| *Cyanistes caeruleus*, *Dendrocopos major*, *Phylloscopus collybita* | 7 each | 4 each | |
| *Troglodytes troglodytes* | 9 | 4 | |
| *Passer domesticus* | 12 | 4 | |
| *Sylvia atricapilla* | 11 | 3 | |
| *Aegithalos caudatus*, *Cettia cetti* | 6, 5 | 2, 2 | Short calls |
| ***Turdus merula*** | **30** | **0** | **Known error, see below** |

Every species that was predicted at 0.6, except the three reviewed below,
was predicted only in its own recordings (precision 100 % per species).

## Known errors

1. **The blackbird is not recognised.** In two blackbird recordings
   (XC442745 from the corpus of #8 and XC466535 from Paris, 30 windows), BirdNET's best blackbird
   score is 0.24, and other species outrank it in the same windows. Without
   the filter, the Australian rainbow lorikeet (up to 0.75) appears instead;
   with it, *Cyanistes caeruleus* appears in the Paris recording at 0.5 but
   not at 0.6. A species threshold low enough to catch the blackbird (≈ 0.1)
   would recover only 5 of 30 windows and admit many wrong candidates, so it
   is not set. The blackbird is the most common bird around the station:
   **do not use it in the final demonstration (#31)**, and say on the
   dashboard that a missing blackbird is a known limitation.
2. **Hiss-like noise.** White noise at −30 dBFS scores 0.51–0.57 as a lesser
   spotted woodpecker. 0.6 is above it, but not by much. A cheap microphone's
   self-noise may look like this: measure it on the Pi with the station's
   microphone in a quiet room (the soak run of #15 reports levels) before
   lowering the threshold.
3. **Detections that disagree with the labels at 0.6** (listening review
   pending; a confirmed background bird counts as correct):

   | Recording | Label | Second | Detected | Score |
   |---|---|---|---|---|
   | XC507922 | *Erithacus rubecula* | 12 | *Curruca communis* | 0.89 |
   | XC108354 | *Columba palumbus* | 30 | *Fringilla coelebs* | 0.65 |
   | XC309807 | *Dendrocopos major* | 6 | *Luscinia megarhynchos* | 0.70 |

   To review: open the recording's page (linked in the evidence report),
   listen around that second, and write
   `recording,offset_s,species,verdict` with `background` or `false` into a
   CSV. Rerun with `--review` and the report shows precision after review.
4. **Many species are found in under half their windows** (robin, house
   sparrow, wren, blackcap, long-tailed tit, Cetti's warbler). Part of this is
   the weak labels (silent windows), part is the model; only the station's
   own sound can tell how much matters there.

## Limitations

- **Not the station's sound.** These are clean recordings made with
  directional or parabolic microphones close to the bird. The station uses a
  cheap omnidirectional microphone, with distance, wind, traffic and people.
  Expect lower recall there. Precision against the station's own sound
  cannot be measured without recording at the station, which privacy.md
  forbids. The live soak run of #16 on the Pi shows only that silence and
  noise produce no detection.
- **Weak labels** (see above): recall is a lower bound, and precision before
  the listening review counts possible background birds as errors.
- **Small corpus.** 17 recordings of 16 species, one or two recordings each.
  One recording's peculiarities (recordist, equipment, individual bird) weigh
  heavily. A different blackbird recording might behave differently, so the
  blackbird result needs more examples before it is generalised.
- **Negatives without voices.** Recordings with people talking are excluded
  on purpose, so how the model behaves near conversations is not measured.
  Human classes are never published anyway (#16).
- **Model and threshold together.** These numbers hold for BirdNET V2.4,
  sensitivity 1.0, the Bizkaia allowlist and threshold 0.6. Changing any of
  them means rerunning the report.
