"""Golden tests for the script generators.

Payload shapes are copied from real responses captured from the mby-qc tenant, so
these pin actual behaviour rather than an idealised guess. The codepage-28591 case
fails against the pre-0.3.0 implementation, which is the point: it is the regression
test for the bug recorded in specs/000-overview.md section 10.2.
"""

from __future__ import annotations

import pytest

from qlik_admin_mcp.tools.data_products import (
    QLIK_MAIN_TAB,
    build_csv_format,
    build_script,
    codepage_token,
    dataset_table_name,
    generate_datafiles_script,
    generate_sql_load_block,
    parse_sql_table_ref,
)


def datafile_dataset(code_page: int = 28591) -> dict:
    """Region.csv exactly as the data-governance API returned it."""
    return {
        "name": "Region.csv",
        "type": "DELIMETED",  # Qlik's own misspelling; do not "fix" it
        "technicalName": "datasets/Region.csv",
        "spaceId": "SP1",
        "dataAssetInfo": {"dataStoreInfo": {"type": "qix-datafiles", "id": "ST1"}},
        "schema": {
            "dataFields": [
                {"name": "SalesTerritoryKey", "index": 0},
                {"name": "Region", "index": 1},
            ],
            "loadOptions": {
                "qDataFormat": {
                    "qType": "CSV",
                    "qCodePage": code_page,
                    "qLabel": "embedded labels",
                    "qQuote": "msq",
                    "qDelimiter": {"qScriptCode": "'\\t'"},
                }
            },
        },
    }


def connection_dataset() -> dict:
    return {
        "name": "ORDERS",
        "type": "CONNECTION_BASED_DATASET",
        "technicalName": "AHR_DB'.'schema'.'ORDERS",
        "dataAssetInfo": {"dataStoreInfo": {"type": "snowflake", "id": "CONN1"}},
        "schema": {"dataFields": [{"name": "ID", "index": 0}, {"name": "AMT", "index": 1}]},
    }


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Region.csv", "Region"),
        ("Notes.txt", "Notes"),
        ("Store.qvd", "Store"),
        ("Book.xlsx", "Book"),
        ("Old.xls", "Old"),
        ("REGION.CSV", "REGION"),
        ("no_extension", "no_extension"),
        ("dotted.name.csv", "dotted.name"),
    ],
)
def test_dataset_table_name(name, expected):
    assert dataset_table_name(name) == expected


@pytest.mark.parametrize(
    "code_page,expected",
    [
        (65001, "utf8"),
        (1200, "unicode"),
        (1201, "unicode"),
        (1252, "ansi"),
        (28591, "codepage is 28591"),
        (932, "codepage is 932"),
        ("28591", "codepage is 28591"),
        (None, None),
        ("", None),
        ("not a number", None),
    ],
)
def test_codepage_token(code_page, expected):
    assert codepage_token(code_page) == expected


def test_regression_codepage_28591_is_not_dropped():
    """Five of seven datasets on the reference tenant are 28591.

    The old implementation emitted no charset at all for these, so Qlik fell back to
    ANSI and mis-decoded ISO-8859-1 text.
    """
    fmt = build_csv_format(datafile_dataset(28591)["schema"]["loadOptions"])
    assert fmt == "txt, codepage is 28591, embedded labels, msq, delimiter is '\\t'"


def test_codepage_65001_behaviour_is_unchanged():
    fmt = build_csv_format(datafile_dataset(65001)["schema"]["loadOptions"])
    assert fmt == "txt, utf8, embedded labels, msq, delimiter is '\\t'"


def test_delimiter_arrives_pre_quoted_and_is_not_double_quoted():
    fmt = build_csv_format(datafile_dataset()["schema"]["loadOptions"])
    assert "delimiter is '\\t'" in fmt
    assert "delimiter is ''" not in fmt


def test_quote_none_is_omitted():
    options = datafile_dataset()["schema"]["loadOptions"]
    options["qDataFormat"]["qQuote"] = "none"
    assert "none" not in build_csv_format(options)


def test_empty_load_options_yields_empty_format():
    assert build_csv_format({}) == ""


def test_parse_sql_table_ref():
    assert parse_sql_table_ref("AHR_DB'.'schema'.'TABLE") == '"AHR_DB"."schema"."TABLE"'
    assert parse_sql_table_ref("SOLO") == '"SOLO"'
    assert parse_sql_table_ref("") == '""'


def test_datafiles_block_is_byte_exact():
    block = generate_datafiles_script(datafile_dataset(65001), "Sales Space")
    assert block == (
        "[Region]:\n"
        "LOAD\n"
        "    [SalesTerritoryKey],\n"
        "    [Region]\n"
        "FROM [lib://Sales Space:DataFiles/datasets/Region.csv]\n"
        "(txt, utf8, embedded labels, msq, delimiter is '\\t');\n"
    )


def test_datafiles_block_keeps_the_technical_name_subfolder():
    block = generate_datafiles_script(datafile_dataset(), "S")
    assert "lib://S:DataFiles/datasets/Region.csv" in block


def test_fields_are_ordered_by_index():
    dataset = datafile_dataset()
    dataset["schema"]["dataFields"] = [
        {"name": "Second", "index": 1},
        {"name": "First", "index": 0},
    ]
    block = generate_datafiles_script(dataset, "S")
    assert block.index("[First]") < block.index("[Second]")


def test_sql_load_block_is_byte_exact():
    assert generate_sql_load_block(connection_dataset()) == (
        "[ORDERS]:\n"
        "LOAD\n"
        "    [ID],\n"
        "    [AMT];\n"
        'SELECT "ID",\n'
        '    "AMT"\n'
        'FROM "AHR_DB"."schema"."ORDERS";\n'
    )


def test_main_tab_is_always_first():
    """A standing project requirement: the en-US locale block opens every script."""
    script, _ = build_script([(datafile_dataset(), "S")], None)
    assert script.startswith(QLIK_MAIN_TAB)
    assert script[len(QLIK_MAIN_TAB) :].startswith("\n\n///$tab Script\n")
    assert QLIK_MAIN_TAB.startswith("///$tab Main\n")
    assert "SET CollationLocale='en-US';" in QLIK_MAIN_TAB


def test_delimeted_type_routes_through_the_datafiles_branch():
    """It keys off dataStoreInfo.type, never the misspelled `type` field."""
    script, _ = build_script([(datafile_dataset(), "S")], None)
    assert "// TODO" not in script
    assert "lib://S:DataFiles" in script


def test_connection_placeholder_and_warning():
    script, warn = build_script([(connection_dataset(), "DataSpace")], None)
    assert "LIB CONNECT TO [lib://DataSpace:<<CONNECTION_NAME>>];" in script
    assert warn is True


def test_named_connection_suppresses_the_warning():
    script, warn = build_script([(connection_dataset(), "DataSpace")], "MyConn")
    assert "LIB CONNECT TO [lib://DataSpace:MyConn];" in script
    assert warn is False


def test_datasets_sharing_a_connection_are_grouped():
    first = connection_dataset()
    second = connection_dataset()
    second["name"] = "CUSTOMERS"
    script, _ = build_script([(first, "S"), (second, "S")], "Conn")
    assert script.count("LIB CONNECT TO") == 1
    assert "[ORDERS]:" in script and "[CUSTOMERS]:" in script


def test_two_connections_get_numbered_placeholders():
    first = connection_dataset()
    second = connection_dataset()
    second["dataAssetInfo"]["dataStoreInfo"]["id"] = "CONN2"
    script, warn = build_script([(first, "S"), (second, "S")], None)
    assert "<<CONNECTION_NAME_1>>" in script
    assert "<<CONNECTION_NAME_2>>" in script
    assert warn is True


def test_unsupported_source_gets_a_todo():
    unsupported = {
        "name": "Mystery",
        "type": "OTHER",
        "dataAssetInfo": {"dataStoreInfo": {"type": "mystery", "id": "M"}},
        "schema": {},
    }
    script, _ = build_script([(unsupported, "S")], None)
    assert "// TODO: 'Mystery' (type=OTHER, store=mystery)" in script


def test_no_datasets_yields_no_script():
    assert build_script([], None) == (None, False)
