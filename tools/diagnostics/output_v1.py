"""Check one outbound v1 JSON body from stdin or print its schema or a synthetic example."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from pydantic import TypeAdapter

from factorix.application.data_api.contracts_v1 import wire_value
from factorix.application.integration_outputs.wire_v1 import MAX_BODY, Message

ARTIFACTS = Path(__file__).resolve().parents[2] / "apps/web/src/features/integrations"
EXAMPLES = ARTIFACTS / "output-v1.examples.json"
SCHEMA = ARTIFACTS / "output-v1.schema.json"
CONTRACT = TypeAdapter(Message)
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:[.][0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})")
_TIME_FIELDS = ("occurred_at", "source_time", "acquired_at", "last_change_at", "committed_at", "served_at")


def schema() -> dict:
    model = CONTRACT.json_schema(mode="serialization")
    definitions = model["$defs"]
    definitions["Quality"]["description"] = "Source quality. Check freshness and usability separately."
    definitions["Freshness"]["description"] = "Freshness at the time this snapshot was served."
    definitions["Notification"]["description"] = "The event ID must equal the run ID."
    definitions["Notification"]["oneOf"] = [
        {"properties": {"event": {"const": "report." + status.lower()}, "status": {"const": status}}}
        for status in ("COMPLETED", "PARTIAL")
    ]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "FactoriX outbound message v1",
        **model,
    }


def _distinct(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate property")
    return result


def validate(raw: bytes, *, allow_legacy_alarm_numbers: bool = False) -> Message:
    """Check the current output contract. Never send or print captured receiver data."""
    if len(raw) > MAX_BODY:
        raise ValueError("message too large")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_distinct)
    if not isinstance(obj, dict) or type(obj.get("schema_version")) is not int:
        raise ValueError("missing schema version")
    if type(obj.get("test")) is not bool or type(obj.get("replay")) is not bool:
        raise ValueError("invalid flags")
    # Check before the shared input models can normalize unsafe numeric measurements to strings.
    event = CONTRACT.validate_json(raw, strict=True)
    for sample in (obj, *obj.get("items", [])):
        for name in _TIME_FIELDS:
            timestamp = sample.get(name)
            if timestamp is not None and (not isinstance(timestamp, str) or not _TIMESTAMP.fullmatch(timestamp)):
                raise ValueError("expected an offset timestamp")
        value = sample.get("value")
        if allow_legacy_alarm_numbers and sample.get("type") == "alarm.transition" and type(value) is int:
            continue  # Optional receive-only compatibility for events queued before the precision fix.
        if value != wire_value(value):
            raise ValueError("unsafe integer measurement")
    return event


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--schema", action="store_true")
    mode.add_argument("--example", metavar="NAME", help="Print a synthetic body from the UI fixtures.")
    mode.add_argument("--check", action="store_true", help="Check the packaged schema and all examples.")
    args = parser.parse_args(argv)
    try:
        if args.schema:
            print(json.dumps(schema(), indent=2))
        elif args.check or args.example is not None:
            examples = json.loads(EXAMPLES.read_text(encoding="utf-8"), object_pairs_hook=_distinct)
            if args.check:
                if schema() != json.loads(SCHEMA.read_text(encoding="utf-8")) or not examples:
                    raise ValueError("contract mismatch")
                for example in examples.values():
                    validate(json.dumps(example, ensure_ascii=False, allow_nan=False).encode())
                print(f"Outbound v1 schema and {len(examples)} examples match.")
            else:
                raw = json.dumps(examples[args.example], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                validate(raw.encode())
                sys.stdout.buffer.write(raw.encode())
        else:
            validate(sys.stdin.buffer.read(MAX_BODY + 1))
            print("Valid outbound v1 body. Signature and delivery were not checked.")
    except (KeyError, OSError, RecursionError, TypeError, ValueError):
        print("Invalid outbound v1 body, example name or contract file.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
