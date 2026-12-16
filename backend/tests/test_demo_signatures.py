"""The demo signatures given to ClamAV must match the text of the demo files."""

from pathlib import Path

from tools.plant_eicar import DEMO_MARKERS

NDB = Path(__file__).resolve().parents[2] / "clamav" / "safefile-demo.ndb"


def test_every_demo_sample_has_a_matching_signature():
    signatures = {}
    for line in NDB.read_text().splitlines():
        name, _, _, hex_signature = line.split(":")
        signatures[name] = bytes.fromhex(hex_signature).decode()

    assert signatures == {
        f"SafeFile.{kind.capitalize()}.Demo": marker for kind, marker in DEMO_MARKERS.items()
    }
