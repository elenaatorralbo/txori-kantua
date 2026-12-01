"""Audio capture into RAM and BirdNET inference (issues #7, #8, #15–#17), ADR 0006.

``devices``
    USB capture devices and native formats from ``/proc/asound``.
``capture``
    Fixed-size windows read from ``arecord`` into a reused buffer, with
    stall and disconnection detection, and level statistics.
``mic_check``
    Command line: ``python -m txori_kantua.audio.mic_check --help``.
``birdnet``
    BirdNET V2.4 inference on one in-memory window (issue #8); needs the
    ``birdnet`` extra (numpy, ai-edge-litert).
``pipeline``, ``listener``
    Pooled 3 s windows, the bounded drop-oldest queue and the capture thread
    that fills them, with reconnection (issue #15).
``soak``
    Long bounded run with a report: ``python -m txori_kantua.audio.soak --help``.
``detect``
    Normalized detections from the authorised corpus, run twice to check
    they are reproducible (issue #16).
``service``
    The inference service: capture → BirdNET → filter → MQTT
    (``txori-inference``, issues #15–#17).
``filtering``, ``species_list``
    Seasonal/regional allowlist and thresholds from a reviewed configuration,
    and the generator of that configuration from BirdNET's location model
    (issue #17).
``corpus``, ``benchmark``
    Authorised evaluation corpus and the feasibility benchmark:
    ``python -m txori_kantua.audio.benchmark --help``.
"""
