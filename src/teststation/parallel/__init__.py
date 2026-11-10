"""Lightweight parallel batch runner (SCRUM-49): one coordinator sends the same
preset to every station over HTTP at once. Stdlib-only on the station side.

    python -m teststation parallel-station --config config/parallel/station_1.json
    python -m teststation parallel-batch --preset presets/gpio_loopback.yaml
"""
