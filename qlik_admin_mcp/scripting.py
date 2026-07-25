"""Load-script builders.

These are pure functions: dataset metadata in, Qlik script text out. No tool calls
them today. They were the body of qlikcloud_create_app_from_data_product, removed in
v0.4.0 because Qlik's own MCP server covers app creation, and they are kept because
the specced authoring tools (specs/120) generate scripts too and these shapes are
already tested against payloads captured from a real tenant.

QLIK_MAIN_TAB is the durable part: the first tab of every generated script is the
en-US locale block, always, whatever generates the rest.

One fix survives from v0.2.0: the codepage mapping. The old version emitted `utf8`
only for codepage 65001 and silently dropped every other codepage, which produced
charset-less LOAD statements for five of the seven datasets in the reference data
product.
"""

from __future__ import annotations

# The first tab of every generated script is always the en-US locale block.
QLIK_MAIN_TAB = """\
///$tab Main
SET ThousandSep=',';
SET DecimalSep='.';
SET MoneyThousandSep=',';
SET MoneyDecimalSep='.';
SET MoneyFormat='$#,##0.00;-$#,##0.00';
SET TimeFormat='h:mm:ss TT';
SET DateFormat='M/D/YYYY';
SET TimestampFormat='M/D/YYYY h:mm:ss[.fff] TT';
SET FirstWeekDay=6;
SET BrokenWeeks=1;
SET ReferenceDay=0;
SET FirstMonthOfYear=1;
SET CollationLocale='en-US';
SET CreateSearchIndexOnReload=1;
SET MonthNames='Jan;Feb;Mar;Apr;May;Jun;Jul;Aug;Sep;Oct;Nov;Dec';
SET LongMonthNames='January;February;March;April;May;June;July;August;September;October;November;December';
SET DayNames='Mon;Tue;Wed;Thu;Fri;Sat;Sun';
SET LongDayNames='Monday;Tuesday;Wednesday;Thursday;Friday;Saturday;Sunday';
SET NumericalAbbreviation='3:k;6:M;9:G;12:T;15:P;18:E;21:Z;24:Y;-3:m;-6:μ;-9:n;-12:p;-15:f;-18:a;-21:z;-24:y';\
"""

# Qlik format-spec tokens for the codepages that have one. Anything else gets an
# explicit `codepage is N`, which is always valid and never silently wrong.
_CODEPAGE_TOKENS = {65001: "utf8", 1200: "unicode", 1201: "unicode", 1252: "ansi"}

_FILE_EXTENSIONS = (".csv", ".txt", ".qvd", ".xlsx", ".xls")


def build_script(
    datasets: list[tuple[dict, str]], connection_name: str | None
) -> tuple[str | None, bool]:
    """Assemble the full app script. Returns (script, needs_connection_warning)."""
    script_parts: list[str] = []
    conn_groups: dict[str, list[tuple[dict, str]]] = {}

    for dataset, space_name in datasets:
        store_info = (dataset.get("dataAssetInfo") or {}).get("dataStoreInfo") or {}
        store_type = store_info.get("type", "")
        ds_type = dataset.get("type", "")

        if store_type == "qix-datafiles":
            script_parts.append(generate_datafiles_script(dataset, space_name))
        elif ds_type == "CONNECTION_BASED_DATASET":
            store_id = store_info.get("id", "unknown")
            conn_groups.setdefault(store_id, []).append((dataset, space_name))
        else:
            ds_name = dataset.get("name", "unknown")
            script_parts.append(
                f"// TODO: '{ds_name}' (type={ds_type}, store={store_type})"
                " - script generation not supported for this source type\n"
            )

    conn_placeholder_idx = 1
    for _store_id, group in conn_groups.items():
        _, space_name = group[0]
        if connection_name:
            conn_ref = connection_name
        else:
            conn_ref = (
                "<<CONNECTION_NAME>>"
                if len(conn_groups) == 1
                else f"<<CONNECTION_NAME_{conn_placeholder_idx}>>"
            )
            conn_placeholder_idx += 1
        lib_connect = f"LIB CONNECT TO [lib://{space_name}:{conn_ref}];\n"
        load_blocks = "\n".join(generate_sql_load_block(ds) for ds, _ in group)
        script_parts.append(f"{lib_connect}\n{load_blocks}")

    if not script_parts:
        return None, False

    needs_conn_warning = bool(conn_groups) and not connection_name
    script = QLIK_MAIN_TAB + "\n\n///$tab Script\n" + "\n".join(script_parts)
    return script, needs_conn_warning


def dataset_table_name(dataset_name: str) -> str:
    """Strip common file extensions to derive a Qlik table name."""
    for ext in _FILE_EXTENSIONS:
        if dataset_name.lower().endswith(ext):
            return dataset_name[: -len(ext)]
    return dataset_name


def codepage_token(code_page) -> str | None:
    """Qlik format-spec token for a code page.

    Never returns None for a code page that was actually reported: an omitted
    charset makes Qlik fall back to ANSI, which silently mis-decodes ISO-8859-1
    data (codepage 28591 — the majority of datasets in the reference product).
    """
    if code_page in (None, ""):
        return None
    try:
        numeric = int(code_page)
    except (TypeError, ValueError):
        return None
    return _CODEPAGE_TOKENS.get(numeric, f"codepage is {numeric}")


def build_csv_format(load_options: dict) -> str:
    """Build the Qlik format string from qDataFormat metadata."""
    q = (load_options or {}).get("qDataFormat") or {}
    parts = []
    if q.get("qType") == "CSV":
        parts.append("txt")
    token = codepage_token(q.get("qCodePage"))
    if token:
        parts.append(token)
    label = q.get("qLabel", "")
    if label:
        parts.append(label)
    quote = q.get("qQuote", "")
    if quote and str(quote).lower() not in ("", "none"):
        parts.append(quote)
    delim_code = (q.get("qDelimiter") or {}).get("qScriptCode", "")
    if delim_code:
        parts.append(f"delimiter is {delim_code}")
    return ", ".join(parts)


def parse_sql_table_ref(technical_name: str) -> str:
    """Convert technicalName to a double-quoted SQL table reference.

    Input:  AHR_DB'.'schema'.'TABLE
    Output: "AHR_DB"."schema"."TABLE"
    """
    parts = (technical_name or "").split("'.'")
    return ".".join(f'"{p}"' for p in parts)


def generate_datafiles_script(dataset: dict, space_name: str) -> str:
    """LOAD block for a DataFiles (CSV/delimited) dataset."""
    table_name = dataset_table_name(dataset.get("name", "unknown"))
    fields = sorted(
        (dataset.get("schema") or {}).get("dataFields", []) or [],
        key=lambda x: x.get("index", 0),
    )
    field_list = ",\n".join(f"    [{f['name']}]" for f in fields)
    fmt = build_csv_format((dataset.get("schema") or {}).get("loadOptions") or {})
    lib_path = f"lib://{space_name}:DataFiles/{dataset.get('technicalName', '')}"
    return f"[{table_name}]:\nLOAD\n{field_list}\nFROM [{lib_path}]\n({fmt});\n"


def generate_sql_load_block(dataset: dict) -> str:
    """LOAD/SELECT block for a CONNECTION_BASED_DATASET (no LIB CONNECT line)."""
    table_name = dataset.get("name", "unknown")
    fields = sorted(
        (dataset.get("schema") or {}).get("dataFields", []) or [],
        key=lambda x: x.get("index", 0),
    )
    load_fields = ",\n".join(f"    [{f['name']}]" for f in fields)
    select_fields = ",\n    ".join(f'"{f["name"]}"' for f in fields)
    table_ref = parse_sql_table_ref(dataset.get("technicalName", ""))
    return (
        f"[{table_name}]:\nLOAD\n{load_fields};\n"
        f"SELECT {select_fields}\nFROM {table_ref};\n"
    )
