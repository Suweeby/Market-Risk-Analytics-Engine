"""The Power BI files, checked without Power BI: wrong names, price tables, passwords. And the comparison in scripts/check_dashboard.py."""
import json
import re
from pathlib import Path

import pytest

from scripts.check_dashboard import ask, differences

DASHBOARD = Path("dashboard")
MODEL = DASHBOARD / "RiskDesk.SemanticModel" / "definition"
PAGES = DASHBOARD / "RiskDesk.Report" / "definition" / "pages"
RESULT_TABLES = {"backtest_result", "daily_var", "dim_date", "greek_exposure", "pnl_attribution", "portfolio_position", "stress_result",
                 "v_backtest", "var_driver"}
needs_dashboard = pytest.mark.skipif(not MODEL.exists(), reason="the dashboard folder is not in the Docker image")


def read_model() -> tuple[dict[str, set], dict[str, set], str]:
    """The columns and the measures of each table, and all formulas."""
    columns, measures, formulas = {}, {}, []
    for path in (MODEL / "tables").glob("*.tmdl"):
        text = path.read_text(encoding="utf-8")
        found = re.findall(r"^\t(column|measure) (?:'([^']+)'|(\w+))( =.*?)?$(.*?)(?=^\t\S|\Z)", text, re.M | re.S)
        columns[path.stem] = {quoted or plain for kind, quoted, plain, _, _ in found if kind == "column"}
        measures[path.stem] = {quoted or plain for kind, quoted, plain, _, _ in found if kind == "measure"}
        formulas += [start + re.split(r"^\t\t(?=\w+(?::|$))", rest, maxsplit=1, flags=re.M)[0] for _, _, _, start, rest in found if start]
    return columns, measures, "\n".join(formulas)


def unknown_names(formulas: str, columns: dict[str, set], measures: dict[str, set]) -> list[str]:
    """Every table[column] and [measure] in the formulas that the model doesn't have."""
    wrong = [f"{table}[{name}]" for table, name in re.findall(r"(\w+)\[([^\]]+)\]", formulas) if name not in columns.get(table, ())]
    known = set().union(*measures.values()) | set(re.findall(r'"(\w+)"', formulas))     # a formula may also make a column of its own, as "total"
    return wrong + [f"[{name}]" for name in re.findall(r"(?<!\w)\[([^\]]+)\]", formulas) if name not in known]


def fields(part) -> list[tuple[str, str]]:
    """Every (table, field) that a page or a box uses."""
    if isinstance(part, list):
        return [field for item in part for field in fields(item)]
    if not isinstance(part, dict):
        return []
    own = [(part[kind]["Expression"]["SourceRef"]["Entity"], part[kind]["Property"]) for kind in ("Column", "Measure")
           if "Entity" in part.get(kind, {}).get("Expression", {}).get("SourceRef", {})]
    return own + fields(list(part.values()))


@needs_dashboard
def test_every_name_in_a_formula_exists():
    columns, measures, formulas = read_model()
    assert sum(map(len, measures.values())) >= 46 and formulas.count("CALCULATE") > 20      # the reader really found them
    assert unknown_names(formulas, columns, measures) == []
    assert unknown_names("SUM(daily_var[var_59]) + [VaR 59%]", columns, measures) == ["daily_var[var_59]", "[VaR 59%]"]


@needs_dashboard
def test_every_field_on_a_page_exists():
    columns, measures, _ = read_model()
    order = json.loads((PAGES / "pages.json").read_text(encoding="utf-8-sig"))["pageOrder"]
    assert order == ["risk_summary", "backtest", "stress", "derivatives"]
    for page in order:
        used = {field for path in (PAGES / page).rglob("*.json") for field in fields(json.loads(path.read_text(encoding="utf-8-sig")))}
        assert len(used) > 5, page
        assert [f for f in used if f[1] not in columns.get(f[0], set()) | measures.get(f[0], set())] == [], page


@needs_dashboard
def test_only_result_tables_are_loaded():
    loaded = {name for path in (MODEL / "tables").glob("*.tmdl") for name in re.findall(r'Item="(\w+)"', path.read_text(encoding="utf-8"))}
    assert loaded == RESULT_TABLES


@needs_dashboard
def test_no_password_and_no_data_in_the_files():
    files = [p for p in DASHBOARD.rglob("*") if p.suffix in {".tmdl", ".json", ".pbip", ".pbir", ".pbism"} and ".pbi" not in p.parts]
    assert len(files) > 40
    assert [p for p in files if re.search(r"password|riskdesk_user|pwd\s*=", p.read_text(encoding="utf-8-sig"), re.I)] == []
    assert "**/.pbi/cache.abf" in Path(".gitignore").read_text(encoding="utf-8").splitlines()


@needs_dashboard
def test_the_date_beside_the_var_is_the_day_of_that_var():
    """After  portfolio --load  without  daily_var --load  the portfolio is newer than the VaR. The card must not show its date then."""
    text = (MODEL / "tables" / "_Measures.tmdl").read_text(encoding="utf-8")
    days = re.findall(r"measure '(?:VaR 95%|VaR 99%|ES 97\.5%)' =\n\s+VAR newest = (.+)", text)
    assert days == re.findall(r"measure 'Prices as of' = (.+)", text) * 3


def test_ask_writes_a_query():
    assert ask("", "VaR 95%") == 'EVALUATE ROW("m0", [VaR 95%])'
    assert ask("t[c]", "A", "B", where="t[d] = 1") == 'EVALUATE CALCULATETABLE(SUMMARIZECOLUMNS(t[c], "m0", [A], "m1", [B]), t[d] = 1)'


def test_differences_finds_every_kind_of_mistake():
    right = [("a", 1.0, None), ("b", 2.0, "x")]
    assert differences([["a", 1.0 + 1e-9, None], ["b", 2.0, "x"]], right, 1) == []
    assert differences([["a", 1.0, None], ["b", 2.1, "x"]], right, 1) == [(("b",), [2.1, "x"], [2.0, "x"])]         # wrong number
    assert differences([["a", 1.0, None], ["b", 2.0, "y"]], right, 1) == [(("b",), [2.0, "y"], [2.0, "x"])]         # wrong text
    assert differences([["a", 1.0, None]], right, 1) == [(("b",), None, [2.0, "x"])]                                # missing row
    assert differences([["a", 1.0, None], ["b", 2.0, "x"], ["c", 3.0, None]], right, 1) == [(("c",), [3.0, None], None)]   # extra row
    assert differences([["a", None, None], ["b", 2.0, "x"]], right, 1) == [(("a",), None, [1.0, None])]             # empty where a number belongs


def test_differences_expects_empty_answers_to_be_empty():
    assert differences([[None, None]], [], 0) == []
    assert differences([[None, 5.0]], [], 0) == [((), [None, 5.0], None)]
    assert differences([["", 5.0]], [(None, 5.0)], 0) == []          # Power BI's empty text is SQL's NULL


@needs_dashboard
def test_the_readme_steps_work_with_the_docker_database_too():
    """That database has another admin than an installed Postgres, and another port."""
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    admin, database = (re.search(rf"POSTGRES_{name}: (\S+)", compose)[1] for name in ("USER", "DB"))
    port = re.search(r'"127\.0\.0\.1:(\d+):5432"', compose)[1]
    steps = Path("README.md").read_text(encoding="utf-8").split("## The dashboard")[1].split("\n## ")[0]
    assert f"`localhost:{port}`" in steps                           # for Power BI
    assert f"`DB_PORT={port}`" in steps                             # for check_dashboard
    header = Path("sql/04_reader_role.sql").read_text(encoding="utf-8").split("\\set")[0]
    login = f"docker compose exec db psql -U {admin} -d {database}"
    assert f"{login} -f /sql/04_reader_role.sql\n" in header
    assert f'{login} -c "\\password riskdesk_reader"\n' in header
