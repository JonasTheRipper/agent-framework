"""Structured QA report submission."""
from typing import Callable

from tools.tool import Tool


CATEGORIES = [
    "implementation_defect", "test_defect", "documentation_defect",
    "environment_defect", "improvement", "unknown",
]


def create_report_tool(handler: Callable) -> Tool:
    return Tool(
        name="submit_test_report",
        description=("Submit the final structured review as a separate final tool call. "
                     "Classify the cause of failures, not just their severity."),
        parameters={
            "type": "object",
            "properties": {
                "project": {"type": "string", "pattern": "^[a-zA-Z][a-zA-Z0-9_-]{0,63}$"},
                "summary": {"type": "string", "maxLength": 8000},
                "findings": {"type": "array", "maxItems": 30, "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "maxLength": 512},
                        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "info"]},
                        "category": {"type": "string", "enum": CATEGORIES},
                        "description": {"type": "string", "maxLength": 4000},
                        "evidence": {"type": "string", "maxLength": 4000},
                        "recommendation": {"type": "string", "maxLength": 4000},
                        "verified": {"type": "boolean"},
                    },
                    "required": ["title", "severity", "category", "description", "evidence", "recommendation", "verified"],
                    "additionalProperties": False,
                }},
            },
            "required": ["project", "summary", "findings"],
            "additionalProperties": False,
        },
        handler=handler,
    )
