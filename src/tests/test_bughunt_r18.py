# SPDX-License-Identifier: Apache-2.0
"""R18 bughunt round: ledger bounded-tail line-boundary regression.

Plan section: 5 (ledger.jsonl is the event record; health reads a bounded
tail), 7 (health cost/stall projections). Covers the ``Ledger.read_tail``
finding: when the tail window started exactly at a JSONL line boundary, the
first intact line in the window was silently dropped as if it were partial,
so the health endpoint's cost summary and stall projection could under-count
by one event per probe.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.ledger import Ledger, cost_summary


def _write_lines(path: Path, payloads: list[bytes], *, trailing_newline: bool = True) -> int:
    """Write raw JSONL lines; return the resulting file size."""
    chunks = [payload + b"\n" for payload in payloads]
    if chunks and not trailing_newline:
        chunks[-1] = chunks[-1][:-1]
    data = b"".join(chunks)
    path.write_bytes(data)
    return len(data)


class LedgerReadTailBoundaryTests(unittest.TestCase):
    def test_boundary_aligned_offset_keeps_intact_first_line(self):
        """The regression: an offset exactly at a line start must not drop it.

        ``size - max_bytes`` landing on a newline-aligned offset means every
        line in the window is complete. The old code dropped the first line
        unconditionally for any non-zero offset, so ``{"n":3}`` vanished from
        the health cost/stall projections whenever the 1 MiB window began
        exactly at a line boundary.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            size = _write_lines(
                path,
                [b'{"n":1}', b'{"n":2}', b'{"n":3}'],
            )
            self.assertEqual(size, 24)
            ledger = Ledger(path)
            # offset 8: byte 7 is the newline ending line 1 -> boundary.
            tail = ledger.read_tail(max_bytes=16, max_events=100)
            self.assertEqual([event["n"] for event in tail], [2, 3])
            # offset 16: byte 15 is the newline ending line 2 -> boundary.
            tail = ledger.read_tail(max_bytes=8, max_events=100)
            self.assertEqual([event["n"] for event in tail], [3])

    def test_mid_file_offset_still_drops_partial_first_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            _write_lines(path, [b'{"n":1}', b'{"n":2}', b'{"n":3}'])
            ledger = Ledger(path)
            # offset 12 lands mid-line 2: the partial remainder must be
            # dropped, leaving only the complete line 3.
            tail = ledger.read_tail(max_bytes=12, max_events=100)
            self.assertEqual([event["n"] for event in tail], [3])
            # offset 20 lands mid-line 3: nothing complete remains.
            tail = ledger.read_tail(max_bytes=4, max_events=100)
            self.assertEqual(tail, [])

    def test_sweep_every_offset_matches_complete_lines_in_window(self):
        """Invariant: read_tail returns exactly the lines fully in the window.

        A line starting at offset ``o`` is complete inside the window, while
        a line starting before ``o`` is partial and must be dropped. This is
        checked for every ``max_bytes`` from 1 to size+3.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            payloads = [
                json.dumps({"kind": "note", "index": index}).encode()
                for index in range(40)
            ]
            size = _write_lines(path, payloads)
            starts: list[int] = []
            offset = 0
            for payload in payloads:
                starts.append(offset)
                offset += len(payload) + 1
            ledger = Ledger(path)
            for max_bytes in range(1, size + 4):
                window_offset = max(0, size - max_bytes)
                expected = [
                    index
                    for index, start in enumerate(starts)
                    if start >= window_offset
                ]
                tail = ledger.read_tail(max_bytes=max_bytes, max_events=10_000)
                got = [event["index"] for event in tail]
                self.assertEqual(
                    got,
                    expected,
                    msg=f"max_bytes={max_bytes} window_offset={window_offset}",
                )

    def test_boundary_without_trailing_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            size = _write_lines(
                path,
                [b'{"n":1}', b'{"n":2}', b'{"n":3}'],
                trailing_newline=False,
            )
            ledger = Ledger(path)
            # Final line has no newline; a boundary-aligned offset before it
            # must still return it.
            tail = ledger.read_tail(max_bytes=size - 8, max_events=100)
            self.assertEqual([event["n"] for event in tail], [2, 3])
            tail = ledger.read_tail(max_bytes=size - 16, max_events=100)
            self.assertEqual([event["n"] for event in tail], [3])

    def test_max_events_cap_still_applies_at_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            _write_lines(
                path,
                [json.dumps({"n": index}).encode() for index in range(10)],
            )
            ledger = Ledger(path)
            tail = ledger.read_tail(max_bytes=40, max_events=2)
            self.assertEqual(len(tail), 2)
            self.assertEqual([event["n"] for event in tail], [8, 9])

    def test_cost_summary_counts_boundary_aligned_events(self):
        """Health cost projection: boundary-aligned cost events must count."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            line_one = (
                b'{"kind":"cost","task_id":"t","amount_usd":0.5,'
                b'"cost_kind":"reported"}\n'
            )
            line_two = (
                b'{"kind":"cost","task_id":"t","amount_usd":0.25,'
                b'"cost_kind":"reported"}\n'
            )
            path.write_bytes(line_one + line_two)
            size = path.stat().st_size
            offset = len(line_one)  # boundary-aligned at line two
            tail = Ledger(path).read_tail(
                max_bytes=size - offset, max_events=100
            )
            summary = cost_summary(tail)
            self.assertEqual(summary["reported_usd"], 0.25)
            self.assertEqual(summary["unknown_count"], 0)


if __name__ == "__main__":
    unittest.main()