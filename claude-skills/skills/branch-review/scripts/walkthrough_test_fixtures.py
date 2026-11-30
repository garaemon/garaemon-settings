"""Sample walkthrough data shared by the walkthrough tests."""

from __future__ import annotations

from typing import Any

from render_walkthrough import FileChange, RangeSnapshot, parse_unified_diff

SAMPLE_DIFF = """\
diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,4 +1,5 @@
 import os
-limit = 1
+limit = 3
+retries = limit
 print(limit)
-print("bye")
\\ No newline at end of file
"""

# A 1x1 transparent PNG, the smallest file the figure checks accept.
TINY_PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)


def build_sample_snapshot() -> RangeSnapshot:
    return RangeSnapshot(
        changes=(
            FileChange(path="app.py", status="M", additions=2, deletions=2, is_binary=False),
            FileChange(path="uv.lock", status="M", additions=9, deletions=1, is_binary=False),
        ),
        lines_by_path={"app.py": tuple(parse_unified_diff(SAMPLE_DIFF))},
    )


def build_sample_diagram() -> dict[str, Any]:
    return {
        "caption": "The limit feeds the retry loop.",
        "nodes": [
            {"id": "limit", "label": "limit = 3", "column": 0, "row": 0, "point": "raise"},
            {"id": "retries", "label": "retry loop", "column": 1, "row": 0, "point": "reuse"},
            {"id": "api", "label": "upstream API", "column": 1, "row": 1},
        ],
        "edges": [
            {"from": "limit", "to": "retries", "label": "bounds"},
            {"from": "retries", "to": "api", "label": "calls"},
        ],
    }


def build_sample_walkthrough() -> dict[str, Any]:
    return {
        "title": "Walkthrough: raise the retry limit",
        "summary": "Raise the retry limit to 3 and let the retry loop reuse it.",
        "language": "en",
        "base": "aaaaaaa",
        "head": "bbbbbbb",
        "motivation": {"text": "The upstream API fails under load."},
        "approach": {
            "summary": "Raise the limit and reuse it for retries.",
            "points": [
                {"id": "raise", "title": "Raise the limit", "text": "Three tries cover the outage."},
                {"id": "reuse", "title": "Reuse the limit", "text": "Retries read one constant."},
            ],
            "diagram": build_sample_diagram(),
        },
        "steps": [
            {
                "title": "Raise the limit",
                "summary": "The limit moves from 1 to 3.",
                "points": ["raise", "reuse"],
                "excerpts": [
                    {
                        "path": "app.py",
                        "start_line": 1,
                        "end_line": 4,
                        "notes": [
                            {
                                "line": 2,
                                "question": "Why 3?",
                                "answer": "Three covers the p99 outage <length>.",
                            }
                        ],
                    }
                ],
            }
        ],
        "skipped": [{"path": "uv.lock", "reason": "Generated lockfile."}],
    }
