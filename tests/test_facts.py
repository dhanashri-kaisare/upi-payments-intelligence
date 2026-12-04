import pandas as pd
import pytest

from etl import run_etl
from etl_banks import run_bank_etl
from facts import END, START, facts_markdown, update_readme
from warehouse import Warehouse
from conftest import make_bank_rows, make_rows, write_bank_file, write_raw


@pytest.fixture
def loaded(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw, make_rows(start="2026-06-01", months=5, base_vol=20000, growth=500))
    write_bank_file(raw, make_bank_rows(20, td_overrides={1: 3.0}, seed=3))
    url = f"duckdb:///{tmp_path / 'f.duckdb'}"
    run_etl(raw, url)
    run_bank_etl(raw, url)
    wh = Warehouse(url)
    yield wh
    wh.close()


def test_numbers_in_the_facts_block_match_the_data(loaded):
    md = facts_markdown(loaded)
    nat = loaded.query("SELECT * FROM upi_monthly ORDER BY month_start")
    growth = (nat["avg_daily_volume_mn"].iloc[-1] / nat["avg_daily_volume_mn"].iloc[0] - 1) * 100
    assert f"{growth:+,.0f}% growth in average daily transaction volume" in md
    b = loaded.query("SELECT * FROM upi_remitter_banks")
    ok = (b["total_volume_mn"] * b["approved_pct"]).sum() / b["total_volume_mn"].sum()
    assert f"20 remitter banks, volume-weighted national approval rate {ok:.2f}%" in md
    assert "Test Bank 01" in md and "technical-decline outliers" in md
    assert "single-month snapshot" in md and "no gaps in the calendar" in md


def test_block_works_without_bank_data(tmp_path):
    raw = tmp_path / "raw"
    write_raw(raw, make_rows(months=3))
    url = f"duckdb:///{tmp_path / 'm.duckdb'}"
    run_etl(raw, url)
    wh = Warehouse(url)
    md = facts_markdown(wh)
    wh.close()
    assert "National" in md and "Bank-wise data" not in md


def test_update_readme_replaces_only_the_marked_block(tmp_path):
    p = tmp_path / "README.md"
    p.write_text(f"# T\nkeep above\n{START}\nOLD\n{END}\nkeep below\n", encoding="utf-8")
    update_readme("NEW BLOCK", p)
    assert p.read_text(encoding="utf-8") == f"# T\nkeep above\n{START}\nNEW BLOCK\n{END}\nkeep below\n"


def test_update_readme_refuses_without_markers(tmp_path):
    p = tmp_path / "README.md"
    p.write_text("# no markers", encoding="utf-8")
    with pytest.raises(SystemExit):
        update_readme("x", p)
