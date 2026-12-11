import random
from datetime import datetime, timedelta, timezone

from simulator_v2 import generate_sample


SAMPLE_COUNT = 900
ELAPSED_SECONDS = 1.0
TOLERANCE_KWH = 1e-12


def main() -> int:
    rng = random.Random(42)

    boot_id = 123456789
    energy_kwh = 0.0
    expected_energy_kwh = 0.0

    previous_payload_energy = -1.0

    start_time = datetime(
        2026,
        12,
        11,
        0,
        0,
        0,
        tzinfo=timezone.utc,
    )

    last_payload = None

    for seq in range(SAMPLE_COUNT):
        now_utc = start_time + timedelta(seconds=seq)

        payload, energy_kwh = generate_sample(
            boot_id=boot_id,
            seq=seq,
            energy_kwh=energy_kwh,
            elapsed=ELAPSED_SECONDS,
            rng=rng,
            now_utc=now_utc,
        )

        expected_energy_kwh += (
            payload["p"] * ELAPSED_SECONDS / 3_600_000
        )

        if payload["boot"] != boot_id:
            raise AssertionError("Boot ID changed unexpectedly")

        if payload["seq"] != seq:
            raise AssertionError("Sequence number mismatch")

        if payload["is_simulated"] is not True:
            raise AssertionError("Simulation marker is missing")

        if payload["e"] < previous_payload_energy:
            raise AssertionError("Energy decreased")

        previous_payload_energy = payload["e"]
        last_payload = payload

    absolute_error = abs(
        energy_kwh - expected_energy_kwh
    )

    print("=" * 60)
    print("ENERGY INTEGRATION UNIT TEST")
    print("=" * 60)
    print("Samples:", SAMPLE_COUNT)
    print("Simulated duration:", SAMPLE_COUNT, "seconds")
    print(
        "Expected energy:",
        f"{expected_energy_kwh:.12f}",
        "kWh",
    )
    print(
        "Internal energy:",
        f"{energy_kwh:.12f}",
        "kWh",
    )
    print(
        "Payload energy:",
        f"{last_payload['e']:.8f}",
        "kWh",
    )
    print(
        "Absolute internal error:",
        f"{absolute_error:.16f}",
        "kWh",
    )
    print("=" * 60)

    if absolute_error > TOLERANCE_KWH:
        print("RESULT: ENERGY TEST FAILED")
        return 1

    if abs(last_payload["e"] - round(energy_kwh, 8)) > 1e-12:
        print("RESULT: PAYLOAD ROUNDING TEST FAILED")
        return 1

    print("RESULT: ENERGY TEST PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())