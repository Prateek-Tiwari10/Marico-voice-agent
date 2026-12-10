"""Checks recorded retailer lines end to end: STT, LLM extraction, catalogue and unit resolution.

Each case in tests/audio/cases.json names an audio file and the expected result. The
table shows what was heard and understood, and whether it matches.

    python scripts/match_test.py            # recorded audio (needs Sarvam and Groq keys)
    python scripts/match_test.py --text     # the written line instead of audio (Groq only)
"""

import argparse
import json
import logging
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.agent import respond  # noqa: E402
from app.llm import LLMError  # noqa: E402
from app.session import CallSession  # noqa: E402
from app.voice import VoiceError, transcribe  # noqa: E402

CASES_FILE = Path(__file__).resolve().parent.parent / "tests" / "audio" / "cases.json"
DEFAULT_RETAILER = "R002"


def _expected_pairs(expected: list[dict]) -> list[tuple[str, int]]:
    return sorted((item["sku_id"], item["packs"]) for item in expected if "sku_id" in item)


def _resolved_pairs(understood: list[dict]) -> list[tuple[str, int]]:
    return sorted((item["sku_id"], item["packs"]) for item in understood if item["status"] == "resolved")


def _understood(session: CallSession) -> list[dict]:
    """What find_product returned during the turn, in the shape the table prints."""
    results = [entry["result"] for entry in session.tool_log if entry["name"] == "find_product"]
    return [
        {"status": result.get("status", "error"), "sku_id": result.get("sku_id"), "packs": result.get("packs")}
        for result in results
    ]


def _label(pairs: list[tuple[str, int]], understood: list[dict] | None = None) -> str:
    parts = [f"{sku}×{packs}" for sku, packs in pairs]
    if understood is not None:
        parts += [item["status"] for item in understood if item["status"] != "resolved"]
    return ", ".join(parts) or "clarify"


def run_case(case: dict, audio_dir: Path, use_text: bool) -> dict:
    """Runs one case and returns the row for the results table."""
    session = CallSession(case.get("retailer_id", DEFAULT_RETAILER))
    session.identity_verified = True
    row = {"file": case["file"], "stt_ms": 0, "llm_ms": 0}

    if use_text:
        text, language = case["say"], "text"
    else:
        path = audio_dir / case["file"]
        if not path.exists():
            return {**row, "status": "missing"}
        transcript = transcribe(path.read_bytes(), path.name)
        text, language, row["stt_ms"] = transcript.text, transcript.language_code, transcript.ms

    if case.get("context"):
        session.messages.append({"role": "assistant", "content": case["context"]})
    reply = respond(session, text, None if use_text else language)
    understood = _understood(session)

    expected = _expected_pairs(case["expected"])
    got = _resolved_pairs(understood)
    return {
        **row,
        "status": "ran",
        "transcript": text,
        "language": language,
        "understood": _label(got, understood),
        "expected": _label(expected),
        "sku_ok": sorted(sku for sku, _ in got) == sorted(sku for sku, _ in expected),
        "qty_ok": got == expected,
        "llm_ms": reply.llm_ms,
    }


def print_table(rows: list[dict]) -> None:
    header = f"{'file':<30} {'transcript':<42} {'lang':<6} {'understood':<22} {'expected':<22} {'result':<7} {'STT':>6} {'LLM':>6}"
    print(header)
    print("-" * len(header))
    for row in rows:
        if row["status"] != "ran":
            print(f"{row['file']:<30} {row['status']}")
            continue
        result = "pass" if row["sku_ok"] and row["qty_ok"] else "FAIL"
        print(
            f"{row['file']:<30} {row['transcript'][:42]:<42} {row['language'][:6]:<6} "
            f"{row['understood'][:22]:<22} {row['expected'][:22]:<22} {result:<7} "
            f"{row['stt_ms']:>6} {row['llm_ms']:>6}"
        )

    ran = [row for row in rows if row["status"] == "ran"]
    if not ran:
        print("\nNo cases ran.")
        return
    count = len(ran)
    print(f"\nCases run       {count} of {len(rows)}")
    print(f"SKU accuracy    {sum(r['sku_ok'] for r in ran) / count:.0%}")
    print(f"Qty accuracy    {sum(r['qty_ok'] for r in ran) / count:.0%}")
    print(f"Fully correct   {sum(r['sku_ok'] and r['qty_ok'] for r in ran)} of {count}")
    if any(r["stt_ms"] for r in ran):
        print(f"Average STT     {sum(r['stt_ms'] for r in ran) / count:.0f} ms")
    print(f"Average LLM     {sum(r['llm_ms'] for r in ran) / count:.0f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=CASES_FILE, help="cases JSON file")
    parser.add_argument("--text", action="store_true", help="use the written line instead of audio")
    args = parser.parse_args()
    # Tool calls write outcome files; they go to a scratch folder, not the real outputs.
    config.OUTPUT_DIR = Path(tempfile.mkdtemp(prefix="match-test-"))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    cases = json.loads(args.cases.read_text())
    rows = []
    for case in cases:
        try:
            rows.append(run_case(case, args.cases.parent, args.text))
        except (VoiceError, LLMError) as error:
            rows.append({"file": case["file"], "status": f"error: {error}"})
    print_table(rows)


if __name__ == "__main__":
    main()
