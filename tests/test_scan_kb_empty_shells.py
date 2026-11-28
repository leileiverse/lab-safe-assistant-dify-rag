import importlib.util
import sys
from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "scripts" / "scan_kb_empty_shells.py"
spec = importlib.util.spec_from_file_location("scan_kb_empty_shells", SCRIPT)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def test_scan_text_flags_table_of_contents_and_short_effective_text():
    result = module.scan_text("TABLE OF CONTENTS\nIntroduction ........ 1\nReferences ........ 4")
    assert "toc_marker" in result.rules
    assert "reference_marker" in result.rules
    assert result.score >= 4


def test_scan_text_keeps_substantive_safety_guidance_below_threshold():
    text = (
        "Wear splash goggles and chemical-resistant gloves when transferring acids. "
        "Work inside a functioning fume hood, keep the sash low, and neutralize spills "
        "according to the laboratory emergency plan."
    )
    result = module.scan_text(text)
    assert result.score < module.DEFAULT_THRESHOLD
    assert result.rules == []


def test_source_group_and_calibration_are_deterministic():
    assert module.source_group("KB-BLK-9045") == "KB"
    assert module.source_group("EXT-NIH-BMBL6-029-afd8f0bd79") == "EXT"
    calibration = module.calibrate(
        [("junk-1", "TABLE OF CONTENTS ........ 1", True)],
        [("ok-1", "Wear gloves and use a fume hood for acid transfers.", False)],
    )
    assert calibration["known_junk"] == 1
    assert calibration["normal"] == 1
    assert 0.0 <= calibration["recall"] <= 1.0
    assert 0.0 <= calibration["false_positive_rate"] <= 1.0


def test_project_calibration_catches_all_known_junk_rows():
    rows = module.read_csv(SCRIPT.parents[1] / "artifacts/eval/retrieval_gold_v1/b_sample.csv")
    calibration = module.deterministic_calibration(rows)
    assert calibration["known_junk"] == 14
    assert calibration["junk_hits"] == 14
