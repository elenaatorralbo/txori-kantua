# Issue #25 — recognition quality on the authorised labelled corpus (off the Pi)

- **Date (UTC):** 2026-12-10T10:05:42Z
- **Run by:** David (laptop)
- **Reviewed by:** _fill in_
- **Issue / PR:** #25 / PR of branch `feature/25-recognition-quality`
- **Commit:** 8a98495 (the uncommitted changes were documentation only)
- **Hardware:** laptop, AMD Ryzen 7 5800X; Debian GNU/Linux 12 (bookworm); x86_64. **Not the Raspberry Pi**; the same model files on the Pi's ARM CPU may give slightly different scores, so rerun there to confirm
- **Relevant versions:** Python 3.11.2; kernel 6.1.0-50-amd64; ai-edge-litert 2.4.1; BirdNET V2.4 FP32 and INT8 from fetch_birdnet.sh
- **Procedure:** `python -m txori_kantua.audio.quality --model-dir <fetch_birdnet.sh directory> --precision fp32`
- **Expected result:** the quality criterion of ADR 0008 is met at the station setting
- **Observed result:** PASS
- **Limitations and pending tests:** public recordings, not the station's microphone; weak labels (window recall is a lower bound); listening review of the three disagreeing detections pending; quality criterion (ADR 0008) pending team agreement. See [recognition-quality.md](../recognition-quality.md)

## Quality criterion (ADR 0008)

Station setting: filter `bizkaia-2026-12-10`, threshold 0.60, model `GLOBAL_6K_V2.4-fp32+sha256.55f3e4055b1a`.

| Part | Required | Measured | Result |
|---|---|---|---|
| False alarms on negative windows | ≤ 2.0 % | 0.0 % (0/70) | PASS |
| Window precision (weak labels, before review) | ≥ 80.0 % | 97.5 % (116/119) | PASS |
| Bird recordings where their species is found | ≥ 80.0 % | 88.2 % (15/17) | PASS |

Window recall 52.5 % (116/221 labelled bird windows) is reported but has no minimum: with weak labels it is a lower bound (a labelled window may hold no song).

## Corpus

221 labelled bird windows from 17 recordings of 16 species; 55 windows from 5 recordings without birds or voices; 15 generated negative windows. Licences and authors are in `quality_corpus.json`.

| Id | Label | Windows | Licence | Author |
|---|---|---|---|---|
| [XC442745](https://commons.wikimedia.org/wiki/File:Turdus_merula_-_Common_Blackbird_XC442745.mp3) | Turdus merula | 12 | CC BY-SA 4.0 | James Ray |
| [XC507922](https://commons.wikimedia.org/wiki/File:Erithacus_rubecula_-_European_Robin_XC507922.mp3) | Erithacus rubecula | 15 | CC BY-SA 4.0 | Marie-Lan Taÿ Pamart |
| [XC405790](https://commons.wikimedia.org/wiki/File:Parus_major_-_Great_Tit_XC405790.mp3) | Parus major | 19 | CC BY-SA 4.0 | Dimitǎr Boevski |
| [XC405787](https://commons.wikimedia.org/wiki/File:Fringilla_coelebs_-_Common_Chaffinch_XC405787.mp3) | Fringilla coelebs | 16 | CC BY-SA 4.0 | Dimitǎr Boevski |
| [XC269087](https://commons.wikimedia.org/wiki/File:Troglodytes_troglodytes_-_Eurasian_Wren_XC269087.mp3) | Troglodytes troglodytes | 9 | CC BY-SA 4.0 | Alexander Kurthy |
| [XC108354](https://commons.wikimedia.org/wiki/File:Columba_palumbus_-_Common_Wood_Pigeon_XC108354.mp3) | Columba palumbus | 20 | CC BY-SA 4.0 | Alexander Kurthy |
| [XC432284](https://commons.wikimedia.org/wiki/File:Cettia_cetti_-_Cetti%27s_Warbler_XC432284.mp3) | Cettia cetti | 5 | CC BY-SA 4.0 | Joost van Bruggen |
| [XC441535](https://commons.wikimedia.org/wiki/File:Phylloscopus_collybita_-_Common_Chiffchaff_XC441535.mp3) | Phylloscopus collybita | 7 | CC BY-SA 4.0 | edwin.s |
| [XC466535](https://commons.wikimedia.org/wiki/File:Turdus_merula_-_Common_Blackbird_XC466535.mp3) | Turdus merula | 18 | CC BY-SA 4.0 | Marie-Lan Taÿ Pamart |
| [XC483089](https://commons.wikimedia.org/wiki/File:Serinus_serinus_-_European_Serin_XC483089.mp3) | Serinus serinus | 21 | CC BY-SA 4.0 | Marie-Lan Taÿ Pamart |
| [XC537413](https://commons.wikimedia.org/wiki/File:Pica_pica_-_Eurasian_Magpie_XC537413.mp3) | Pica pica | 18 | CC BY-SA 4.0 | Benoît Van Hecke |
| [XC539315](https://commons.wikimedia.org/wiki/File:Cyanistes_caeruleus_-_Eurasian_Blue_Tit_XC539315.mp3) | Cyanistes caeruleus | 7 | CC BY-SA 4.0 | Benoît Van Hecke |
| [XC543236](https://commons.wikimedia.org/wiki/File:Sylvia_atricapilla_-_Eurasian_Blackcap_XC543236.mp3) | Sylvia atricapilla | 11 | CC BY-SA 4.0 | Benoît Van Hecke |
| [XC541754](https://commons.wikimedia.org/wiki/File:Turdus_philomelos_-_Song_Thrush_XC541754.mp3) | Turdus philomelos | 18 | CC BY-SA 4.0 | Benoît Van Hecke |
| [XC543237](https://commons.wikimedia.org/wiki/File:Passer_domesticus_-_House_Sparrow_XC543237.mp3) | Passer domesticus | 12 | CC BY-SA 4.0 | Benoît Van Hecke |
| [NEG-rain-thunder](https://commons.wikimedia.org/wiki/File:Rain_and_thunder.ogg) | none | 6 | Public domain | User:Caesar |
| [NEG-rain-window](https://commons.wikimedia.org/wiki/File:Rain_against_the_window.ogg) | none | 27 | Public domain | cori |
| [NEG-heavy-rain](https://commons.wikimedia.org/wiki/File:Heavy_Rain_in_Summer.ogg) | none | 8 | CC BY-SA 3.0 | Fiver, der Hellseher |
| [XC309807](https://commons.wikimedia.org/wiki/File:Dendrocopos_major_-_Great_Spotted_Woodpecker_XC309807.mp3) | Dendrocopos major | 7 | CC BY-SA 4.0 | Alexander Kürthy |
| [XC512590](https://commons.wikimedia.org/wiki/File:Aegithalos_caudatus_-_Long-tailed_Tit_XC512590.mp3) | Aegithalos caudatus | 6 | CC BY-SA 4.0 | Jochem verweij |
| [NEG-rain-roof](https://commons.wikimedia.org/wiki/File:Lluvia_en_techo_de_lamina.wav) | none | 8 | CC BY-SA 4.0 | Doggo19292 |
| [NEG-locomotive](https://commons.wikimedia.org/wiki/File:%C3%96BB_Taurus_Start-Up.ogg) | none | 6 | CC BY-SA 4.0 | 3LM6wjuS |
| SYN-silence | none (generated: silence) | 2 | — | — |
| SYN-white-noise | none (generated: white-noise) | 3 | — | — |
| SYN-pink-noise | none (generated: pink-noise) | 3 | — | — |
| SYN-brown-noise | none (generated: brown-noise) | 3 | — | — |
| SYN-mains-hum | none (generated: mains-hum) | 2 | — | — |
| SYN-tone-1khz | none (generated: tone-1khz) | 2 | — | — |

## Per species at the station setting

| Species | Labelled windows | Found (TP) | Recall | Predicted windows | Wrong predictions (FP) | Precision |
|---|---|---|---|---|---|---|
| *Turdus merula* | 30 | 0 | 0.0 % | 0 | 0 | n/a |
| *Serinus serinus* | 21 | 21 | 100.0 % | 21 | 0 | 100.0 % |
| *Columba palumbus* | 20 | 10 | 50.0 % | 10 | 0 | 100.0 % |
| *Parus major* | 19 | 17 | 89.5 % | 17 | 0 | 100.0 % |
| *Pica pica* | 18 | 15 | 83.3 % | 15 | 0 | 100.0 % |
| *Turdus philomelos* | 18 | 10 | 55.6 % | 10 | 0 | 100.0 % |
| *Fringilla coelebs* | 16 | 11 | 68.8 % | 12 | 1 | 91.7 % |
| *Erithacus rubecula* | 15 | 5 | 33.3 % | 5 | 0 | 100.0 % |
| *Passer domesticus* | 12 | 4 | 33.3 % | 4 | 0 | 100.0 % |
| *Sylvia atricapilla* | 11 | 3 | 27.3 % | 3 | 0 | 100.0 % |
| *Troglodytes troglodytes* | 9 | 4 | 44.4 % | 4 | 0 | 100.0 % |
| *Cyanistes caeruleus* | 7 | 4 | 57.1 % | 4 | 0 | 100.0 % |
| *Dendrocopos major* | 7 | 4 | 57.1 % | 4 | 0 | 100.0 % |
| *Phylloscopus collybita* | 7 | 4 | 57.1 % | 4 | 0 | 100.0 % |
| *Aegithalos caudatus* | 6 | 2 | 33.3 % | 2 | 0 | 100.0 % |
| *Cettia cetti* | 5 | 2 | 40.0 % | 2 | 0 | 100.0 % |
| *Curruca communis* | 0 | 0 | n/a | 1 | 1 | 0.0 % |
| *Luscinia megarhynchos* | 0 | 0 | n/a | 1 | 1 | 0.0 % |

## Confusion matrix (true label × top-1 prediction, windows)

Codes: first three letters of genus and species. `other` is a species with no label in the corpus; `none` means no event.

| True \ predicted | AEGCAU | CETCET | COLPAL | CYACAE | DENMAJ | ERIRUB | FRICOE | PARMAJ | PASDOM | PHYCOL | PICPIC | SERSER | SYLATR | TROTRO | TURMER | TURPHI | other | none | Total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| AEGCAU | 2 | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | 4 | 6 |
| CETCET | · | 2 | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | 3 | 5 |
| COLPAL | · | · | 10 | · | · | · | 1 | · | · | · | · | · | · | · | · | · | · | 9 | 20 |
| CYACAE | · | · | · | 4 | · | · | · | · | · | · | · | · | · | · | · | · | · | 3 | 7 |
| DENMAJ | · | · | · | · | 4 | · | · | · | · | · | · | · | · | · | · | · | 1 | 2 | 7 |
| ERIRUB | · | · | · | · | · | 5 | · | · | · | · | · | · | · | · | · | · | 1 | 9 | 15 |
| FRICOE | · | · | · | · | · | · | 11 | · | · | · | · | · | · | · | · | · | · | 5 | 16 |
| PARMAJ | · | · | · | · | · | · | · | 17 | · | · | · | · | · | · | · | · | · | 2 | 19 |
| PASDOM | · | · | · | · | · | · | · | · | 4 | · | · | · | · | · | · | · | · | 8 | 12 |
| PHYCOL | · | · | · | · | · | · | · | · | · | 4 | · | · | · | · | · | · | · | 3 | 7 |
| PICPIC | · | · | · | · | · | · | · | · | · | · | 15 | · | · | · | · | · | · | 3 | 18 |
| SERSER | · | · | · | · | · | · | · | · | · | · | · | 21 | · | · | · | · | · | · | 21 |
| SYLATR | · | · | · | · | · | · | · | · | · | · | · | · | 3 | · | · | · | · | 8 | 11 |
| TROTRO | · | · | · | · | · | · | · | · | · | · | · | · | · | 4 | · | · | · | 5 | 9 |
| TURMER | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | 30 | 30 |
| TURPHI | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | 10 | · | 8 | 18 |
| none | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | · | 70 | 70 |

Codes: `AEGCAU` *Aegithalos caudatus*, `CETCET` *Cettia cetti*, `COLPAL` *Columba palumbus*, `CYACAE` *Cyanistes caeruleus*, `DENMAJ` *Dendrocopos major*, `ERIRUB` *Erithacus rubecula*, `FRICOE` *Fringilla coelebs*, `PARMAJ` *Parus major*, `PASDOM` *Passer domesticus*, `PHYCOL` *Phylloscopus collybita*, `PICPIC` *Pica pica*, `SERSER` *Serinus serinus*, `SYLATR` *Sylvia atricapilla*, `TROTRO` *Troglodytes troglodytes*, `TURMER` *Turdus merula*, `TURPHI` *Turdus philomelos*.

## Threshold sweep

| Threshold | Precision | Recall (windows) | F1 | False alarms on negatives | Recordings found | Precision without the seasonal filter |
|---|---|---|---|---|---|---|
| 0.10 | 70.7 % (157/222) | 71.0 % (157/221) | 0.71 | 3/70 | 17/17 | 53.2 % (157/295) |
| 0.20 | 86.0 % (148/172) | 67.0 % (148/221) | 0.75 | 3/70 | 17/17 | 69.8 % (148/212) |
| 0.30 | 88.8 % (143/161) | 64.7 % (143/221) | 0.75 | 3/70 | 15/17 | 77.7 % (143/184) |
| 0.40 | 91.8 % (134/146) | 60.6 % (134/221) | 0.73 | 3/70 | 15/17 | 84.3 % (134/159) |
| 0.50 | 92.0 % (127/138) | 57.5 % (127/221) | 0.71 | 3/70 | 15/17 | 85.8 % (127/148) |
| 0.60 | 97.5 % (116/119) | 52.5 % (116/221) | 0.68 | 0/70 | 15/17 | 92.1 % (116/126) |
| 0.70 | 98.2 % (109/111) | 49.3 % (109/221) | 0.66 | 0/70 | 15/17 | 95.6 % (109/114) |
| 0.80 | 99.0 % (101/102) | 45.7 % (101/221) | 0.63 | 0/70 | 15/17 | 98.1 % (101/103) |
| 0.90 | 100.0 % (86/86) | 38.9 % (86/221) | 0.56 | 0/70 | 13/17 | 98.9 % (86/87) |

Lowest threshold meeting the whole criterion: **0.60**.

## Detections that disagree with the labels (3)

Listen to the public recording at the given second and record the verdict in a review CSV (`recording,offset_s,species,verdict` with `background` or `false`).

| Recording | Label | Offset | Detected | Score | Review | Source |
|---|---|---|---|---|---|---|
| XC507922 | Erithacus rubecula | 12 s | *Curruca communis* | 0.89 | pending | [page](https://commons.wikimedia.org/wiki/File:Erithacus_rubecula_-_European_Robin_XC507922.mp3) |
| XC108354 | Columba palumbus | 30 s | *Fringilla coelebs* | 0.65 | pending | [page](https://commons.wikimedia.org/wiki/File:Columba_palumbus_-_Common_Wood_Pigeon_XC108354.mp3) |
| XC309807 | Dendrocopos major | 6 s | *Luscinia megarhynchos* | 0.70 | pending | [page](https://commons.wikimedia.org/wiki/File:Dendrocopos_major_-_Great_Spotted_Woodpecker_XC309807.mp3) |


## Same corpus with the INT8 model

`python -m txori_kantua.audio.quality --model-dir <fetch_birdnet.sh directory> --precision int8`, same commit: **PASS**.

Station setting: filter `bizkaia-2026-12-10`, threshold 0.60, model `GLOBAL_6K_V2.4-int8+sha256.c8354a476d3f`.

| Part | Required | Measured | Result |
|---|---|---|---|
| False alarms on negative windows | ≤ 2.0 % | 0.0 % (0/70) | PASS |
| Window precision (weak labels, before review) | ≥ 80.0 % | 96.7 % (117/121) | PASS |
| Bird recordings where their species is found | ≥ 80.0 % | 88.2 % (15/17) | PASS |
