"""Unit tests for parsing and the data-quality rules (no database)."""
import pandas as pd
import pytest

from etl import NUMERIC, extract, parse_month, validate
from conftest import make_rows, write_raw

COLS = ["source_file", "source_row", "month_raw", *NUMERIC]


def frame(rows):
    df = pd.DataFrame(rows, columns=["month_raw", *NUMERIC])
    df.insert(0, "source_file", "f.csv")
    df.insert(1, "source_row", range(2, len(df) + 2))
    return df[COLS]


@pytest.mark.parametrize("text", ["June-2023", "Jun-2023", "Jun 2023", "Jun-23", "2023-06", "2023-06-01", "  June-2023 "])
def test_parse_month_accepts_npci_formats(text):
    assert parse_month(text) == pd.Timestamp("2023-06-01")


@pytest.mark.parametrize("text", ["", "garbage", "13-2023", None, float("nan")])
def test_parse_month_rejects_garbage(text):
    assert pd.isna(parse_month(text))


def reasons(rejects):
    return sorted(r["reason"] for r in rejects)


def test_clean_rows_pass_and_days_covered_is_derived():
    clean, rej = validate(frame(make_rows(months=3)))
    assert rej == [] and len(clean) == 3
    assert clean["days_covered"].tolist() == [31, 29, 31]  # Jan, Feb (2024 leap), Mar


def test_comma_formatted_and_text_numbers_are_coerced():
    rows = make_rows(months=1)
    rows[0][1] = f"{rows[0][1]:,.2f}"          # "10,000.00" as text
    clean, rej = validate(frame(rows))
    assert rej == [] and clean.loc[0, "volume_mn"] == 10000.0


def test_unparseable_month_is_rejected_with_reason_and_source_row():
    rows = make_rows(months=2)
    rows[1][0] = "Smarch-2024"
    clean, rej = validate(frame(rows))
    assert len(clean) == 1
    assert reasons(rej) == ["unparseable_month"] and rej[0]["source_row"] == 3


@pytest.mark.parametrize("bad,reason", [
    (None, "null_or_non_numeric"), ("n/a", "null_or_non_numeric"),
    (-5, "non_positive_value"), (0, "non_positive_value"),
])
def test_bad_numbers_rejected(bad, reason):
    rows = make_rows(months=2)
    rows[1][1] = bad
    clean, rej = validate(frame(rows))
    assert len(clean) == 1 and reasons(rej) == [reason]


def test_total_not_matching_daily_average_is_rejected():
    rows = make_rows(months=2)
    rows[1][1] = rows[1][1] * 1.5                 # total no longer = avg_daily * whole days
    clean, rej = validate(frame(rows))
    assert reasons(rej) == ["daily_avg_inconsistent"] and len(clean) == 1


def test_more_days_than_the_calendar_month_is_rejected():
    rows = make_rows(months=2, days_override={1: 40})   # Feb cannot have 40 days
    clean, rej = validate(frame(rows))
    assert reasons(rej) == ["daily_avg_inconsistent"]


def test_volume_and_value_must_agree_on_days():
    rows = make_rows(months=2)
    rows[1][3] = rows[1][4] * 28                 # value implies 28 days, volume implies 29
    clean, rej = validate(frame(rows))
    assert reasons(rej) == ["volume_value_days_mismatch"]


def test_partial_month_is_loaded_not_rejected():
    rows = make_rows(months=2, days_override={1: 28})   # Feb 2024 has 29 days; 28 covered
    clean, rej = validate(frame(rows))
    assert rej == [] and clean["days_covered"].tolist() == [31, 28]


def test_identical_duplicate_keeps_first_and_logs_the_extra():
    rows = make_rows(months=2)
    clean, rej = validate(frame(rows + [rows[0]]))
    assert len(clean) == 2 and reasons(rej) == ["duplicate_month_identical"]


def test_conflicting_duplicate_rejects_every_copy():
    rows = make_rows(months=2)
    conflict = list(rows[0]); conflict[1] = conflict[1] + 500; conflict[2] = conflict[1] / 31
    conflict[3] = conflict[1] * 120.0; conflict[4] = conflict[3] / 31
    clean, rej = validate(frame(rows + [conflict]))
    assert len(clean) == 1                                     # only the other month survives
    assert reasons(rej) == ["duplicate_month_conflicting"] * 2


def test_file_with_missing_columns_is_rejected_row_by_row(raw_dir):
    write_raw(raw_dir, [["Jan-2024", 1, 2]], header=["Month", "Volume (In Mn.)", "Something"])
    files, raw, schema_rejects = extract(raw_dir)
    assert raw.empty and len(schema_rejects) == 1
    assert schema_rejects[0]["reason"].startswith("schema_missing_columns")
