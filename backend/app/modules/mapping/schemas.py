"""Pydantic schema for mapping profile definitions (spec 10.3) plus API payloads."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.modules.mapping.targets import TARGETS


class FixedColumn(BaseModel):
    name: str
    start: int = Field(ge=1)
    length: int = Field(ge=1)


class SourceSpec(BaseModel):
    kind: Literal["delimited", "fixed_width", "excel", "json", "xml"]
    encoding: str = "utf-8"
    delimiter: str = ","
    quote: str = '"'
    header_rows: int = Field(1, ge=0, le=20)
    skip_footer_rows: int = Field(0, ge=0, le=20)
    sheet: str | None = None
    record_path: str | None = None
    record_prefix: str | None = None
    fixed_width_columns: list[FixedColumn] = []
    row_filter: str | None = None


class Fingerprint(BaseModel):
    required_headers: list[str] = []
    filename_pattern: str | None = None
    column_count: int | None = None


class FieldMapping(BaseModel):
    target: str
    expr: str | None = None
    const: Any = None

    @model_validator(mode="after")
    def one_of(self):
        if self.expr is None and self.const is None:
            raise ValueError(f"Mapping for {self.target} needs an expression or a constant.")
        return self


class Validation(BaseModel):
    rule: Literal["required", "routing_valid", "range", "business_day", "unique", "regex", "in", "iban_valid", "bic_valid",
                  "max_length", "not_past"]
    field: str | None = None
    fields: list[str] = []
    when: str | None = None
    min: float | None = None
    max: float | None = None
    pattern: str | None = None
    values: list[Any] = []
    length: int | None = None
    severity: Literal["error", "warning"] = "error"
    message: str | None = None


class Aggregate(BaseModel):
    by: list[str]
    fields: dict[str, str] = {}  # target path -> group expression (sum_group/collect_group/first_group/count_group)


class Grouping(BaseModel):
    by: list[str] = []


class ControlTotals(BaseModel):
    expect_count_from: str | None = None
    expect_amount_from: str | None = None
    amount_is_major_units: bool = True


class Routing(BaseModel):
    route_id: str | None = None


class ProfileDefinition(BaseModel):
    source: SourceSpec
    fingerprint: Fingerprint = Fingerprint()
    target: str
    field_mappings: list[FieldMapping] = []
    aggregate: Aggregate | None = None
    validations: list[Validation] = []
    grouping: Grouping = Grouping()
    error_policy: Literal["reject_file", "reject_rows", "hold_for_review"] = "reject_rows"
    control_totals: ControlTotals | None = None
    routing: Routing = Routing()
    defaults: dict[str, Any] = {}

    @model_validator(mode="after")
    def known_target(self):
        if self.target not in TARGETS:
            raise ValueError(f"Unknown target format {self.target}.")
        return self


class ProfileCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    definition: ProfileDefinition
    bank_wide: bool = False
    sample_file_id: str | None = None
    change_note: str = ""
    canvas: dict | None = None


class ProfileUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    definition: ProfileDefinition
    change_note: str = ""
    expected_version: int | None = None
    canvas: dict | None = None


class LookupTableIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_]+$")
    rows: list[dict[str, Any]]
    bank_wide: bool = False


class RowFix(BaseModel):
    row: int
    values: dict[str, Any]


class SuggestRequest(BaseModel):
    target: str
    headers: list[str]
    columns: list[dict] = []
    rows: list[dict] = []
    use_ai: bool = True
