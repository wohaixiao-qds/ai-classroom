from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas import Knowledge
from app.services.generation import GenerationService


def test_knowledge_source_quote_filter(db_path: Path) -> None:
    from app.db import Database

    db = Database(db_path)
    db.initialize()
    dropped = {"pitfalls": 0, "experiences": 0}
    validator = GenerationService._validate_knowledge(
        [{"label": "S1", "text": "This sentence is a reliable source quote."}], dropped
    )
    value = Knowledge.model_validate(
        {
            "concepts": [{"title": "概念", "body": "内容"}],
            "practices": [{"title": "实践", "body": "内容", "code": ""}],
            "pitfalls": [
                {
                    "title": "坑",
                    "symptom": "症状",
                    "cause": "原因",
                    "fix": "避免",
                    "source_ids": ["S1"],
                    "quote": "not present",
                }
            ],
            "experiences": [],
        }
    )
    validator(value)
    assert value.pitfalls == [] and dropped["pitfalls"] == 1


def test_knowledge_validation_filters_quotes_sources_and_required_fields(
    db_path: Path,
) -> None:
    from app.db import Database

    db = Database(db_path)
    db.initialize()
    dropped = {"pitfalls": 0, "experiences": 0}
    validator = GenerationService._validate_knowledge(
        [
            {
                "label": "S1",
                "text": "The application logs the phrase exactly before continuing.",
            },
            {"label": "S2", "text": "A separate source without the quoted phrase."},
        ],
        dropped,
    )
    quote = "THE application\n logs the phrase exactly"
    value = Knowledge.model_validate(
        {
            "concepts": [{"title": "概念", "body": "内容"}],
            "practices": [{"title": "实践", "body": "步骤", "code": ""}],
            "pitfalls": [
                {
                    "title": "可核实条目",
                    "symptom": "现象",
                    "cause": "原因",
                    "fix": "修复",
                    "source_ids": ["S1", "S2", "S9"],
                    "quote": quote,
                },
                {
                    "title": "空引文",
                    "symptom": "现象",
                    "cause": "原因",
                    "fix": "修复",
                    "source_ids": ["S1"],
                    "quote": "   ",
                },
                {
                    "title": "引文过短",
                    "symptom": "现象",
                    "cause": "原因",
                    "fix": "修复",
                    "source_ids": ["S1"],
                    "quote": "short",
                },
                {
                    "title": "出处不匹配",
                    "symptom": "现象",
                    "cause": "原因",
                    "fix": "修复",
                    "source_ids": ["S1"],
                    "quote": "this text does not appear in a source",
                },
                {
                    "title": "   ",
                    "symptom": "现象",
                    "cause": "原因",
                    "fix": "修复",
                    "source_ids": ["S1"],
                    "quote": quote,
                },
            ],
            "experiences": [
                {
                    "title": "可核实经验",
                    "advice": "建议",
                    "applies_when": "条件",
                    "source_ids": ["S1", "S2"],
                    "quote": quote,
                },
                {
                    "title": "缺少建议",
                    "advice": "  ",
                    "applies_when": "条件",
                    "source_ids": ["S1"],
                    "quote": quote,
                },
            ],
        }
    )

    validator(value)
    assert [item.id for item in value.pitfalls] == ["P1"]
    assert value.pitfalls[0].source_ids == ["S1"]
    assert [item.id for item in value.experiences] == ["E1"]
    assert value.experiences[0].source_ids == ["S1"]
    assert dropped == {"pitfalls": 4, "experiences": 1}


@pytest.mark.parametrize(
    ("field", "entry"),
    [
        ("concepts", {"title": "  ", "body": "body"}),
        ("concepts", {"title": "title", "body": "\n  "}),
        ("practices", {"title": "  ", "body": "body", "code": ""}),
        ("practices", {"title": "title", "body": "\n  ", "code": ""}),
    ],
)
def test_concept_and_practice_required_fields_cannot_be_blank(
    field: str, entry: dict[str, str]
) -> None:
    valid_concept = {"title": "概念", "body": "有效内容"}
    valid_practice = {"title": "实践", "body": "有效步骤", "code": ""}
    concepts = [entry] if field == "concepts" else [valid_concept]
    practices = [entry] if field == "practices" else [valid_practice]
    with pytest.raises(ValidationError):
        Knowledge.model_validate({"concepts": concepts, "practices": practices})
