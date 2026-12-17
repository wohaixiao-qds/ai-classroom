FACTUAL_FIELDS = {
    "concept": ("title", "body", "prerequisites", "boundaries", "tradeoffs", "internals"),
    "practice": ("title", "body", "code", "verify"),
    "pitfall": ("title", "symptom", "cause", "fix"),
    "experience": ("title", "advice", "applies_when"),
}
GROUPS = (
    ("concepts", "concept", "C"),
    ("practices", "practice", "PR"),
    ("pitfalls", "pitfall", "P"),
    ("experiences", "experience", "E"),
)
FIELDS_VERSION = "v1"
