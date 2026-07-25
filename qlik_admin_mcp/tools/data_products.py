"""Create an app with a load script generated from a Data Product.

The script generators are carried over from v0.2.0 unchanged, with one fix: the
codepage mapping. The old version emitted `utf8` only for codepage 65001 and
silently dropped every other codepage, which produced charset-less LOAD statements
for five of the seven datasets in the reference data product. See
specs/000-overview.md section 10.2.
"""

from __future__ import annotations

import logging
from typing import Callable, Optional

from mcp.server.fastmcp import FastMCP

from ..client import QlikClient
from ..errors import QlikError, format_error

log = logging.getLogger(__name__)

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


def register(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    guard: Callable[[], str | None],
) -> None:
    @mcp.tool()
    async def qlikcloud_create_app_from_data_product(
        app_name: str,
        data_product_name: Optional[str] = None,
        data_product_id: Optional[str] = None,
        space_id: Optional[str] = None,
        connection_name: Optional[str] = None,
    ) -> str:
        """Create a new Qlik app with a load script generated from a Data Product.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions: creating
        the app needs create rights in the target space, and setting the script needs
        edit rights. A consumer-only user will be refused by Qlik.

        Fetches all datasets in the data product, generates a LOAD script for each one,
        creates an empty app, and sets the script. No Data Manager involved.

        Supported source types:
        - DataFiles (CSV, delimited text): generates LOAD FROM lib://Space:DataFiles/...
        - Connection-based (Snowflake, etc.): generates LIB CONNECT TO + LOAD/SELECT.
          Datasets sharing the same underlying connection are grouped under a single
          LIB CONNECT TO statement.

        For connection-based datasets, provide connection_name (e.g. "MySnowflakeConn")
        so the tool can write LIB CONNECT TO [lib://SpaceName:connection_name]. If
        omitted, a <<CONNECTION_NAME>> placeholder is written and must be filled in
        manually before the script can run.

        Unsupported source types receive a // TODO comment placeholder.

        Provide either data_product_name (searched by name) or data_product_id
        (skips the lookup). If a name search returns more than one match, the tool
        returns the list and asks you to supply the ID instead.

        Args:
            app_name: Name for the new app
            data_product_name: Data product name to search for (partial match)
            data_product_id: Data product ID - skips name lookup
            space_id: Space ID to create the app in (defaults to personal space if omitted)
            connection_name: Qlik connection name for connection-based datasets,
                e.g. "MySnowflakeConn". Ask the user for this if the data product
                contains Snowflake or other connector-based datasets and it was not
                provided.
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None

        if not data_product_name and not data_product_id:
            return "Error: provide either data_product_name or data_product_id."

        try:
            # --- Resolve data product ID from name ---
            if not data_product_id:
                found = await client.get(
                    "/api/v1/items",
                    params=[
                        ("resourceType", "dataproduct"),
                        ("query", data_product_name or ""),
                    ],
                )
                items = found.data
                if not items:
                    return f"Error: no data product found matching '{data_product_name}'."
                if len(items) > 1:
                    matches = "\n".join(
                        f"  {i.get('name')} (id: {i.get('resourceId')})" for i in items
                    )
                    return (
                        f"Multiple data products match '{data_product_name}'. "
                        f"Supply data_product_id instead:\n{matches}"
                    )
                data_product_id = items[0].get("resourceId")

            # --- Fetch dataset IDs from the data product ---
            product = await client.get(
                f"/api/data-governance/data-products/{data_product_id}"
            )
            record = product.json if isinstance(product.json, dict) else {}
            dataset_ids = record.get("datasetIds") or []
            if not dataset_ids:
                return f"Error: data product '{data_product_id}' has no datasets."

            # --- Fetch metadata for each dataset ---
            datasets: list[tuple[dict, str]] = []
            skipped: list[str] = []
            space_name_cache: dict[str, str] = {}

            for ds_id in dataset_ids:
                try:
                    fetched = await client.get(f"/api/data-governance/data-sets/{ds_id}")
                except QlikError as exc:
                    skipped.append(f"{ds_id} (fetch failed: {exc})")
                    continue
                dataset = fetched.json
                if not isinstance(dataset, dict):
                    skipped.append(f"{ds_id} (unexpected response shape)")
                    continue

                ds_space_id = dataset.get("spaceId", "")
                if ds_space_id not in space_name_cache:
                    space_name_cache[ds_space_id] = await _get_space_name(client, ds_space_id)
                datasets.append((dataset, space_name_cache[ds_space_id]))

            if not datasets:
                return (
                    "Error: could not fetch metadata for any dataset in this data "
                    f"product. {'; '.join(skipped)}"
                )

            full_script, needs_conn_warning = build_script(datasets, connection_name)
            if full_script is None:
                return "Error: could not generate script for any dataset in this data product."

            # --- Create the app ---
            app_body: dict = {"attributes": {"name": app_name}}
            if space_id:
                app_body["attributes"]["spaceId"] = space_id
            created = await client.post("/api/v1/apps", json_body=app_body)
            payload = created.json if isinstance(created.json, dict) else {}
            app_id = (payload.get("attributes") or {}).get("id")
            if not app_id:
                return f"Error: could not parse app creation response: {created.text[:500]}"
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)

        # --- Set the script ---
        try:
            await client.post(
                f"/api/v1/apps/{app_id}/scripts", json_body={"script": full_script}
            )
        except (QlikError, ValueError, PermissionError) as exc:
            # The app exists; do not lose the generated script.
            return (
                f"App '{app_name}' created (id: {app_id}) but the script could not be "
                f"set:\n{format_error(exc)}\n\nScript content:\n{full_script}"
            )

        result = [
            f"App '{app_name}' created (id: {app_id}). "
            f"Script set with {len(datasets)} dataset(s)."
        ]
        if needs_conn_warning:
            result.append(
                "The script contains <<CONNECTION_NAME>> placeholder(s). "
                "Open the app's load script editor and replace each placeholder with "
                "the actual Qlik connection name before reloading."
            )
        if skipped:
            result.append(f"Skipped {len(skipped)} dataset(s): {skipped}")
        return "\n".join(result)


# ---------------------------------------------------------------------------
# Script generation (pure functions)
# ---------------------------------------------------------------------------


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


async def _get_space_name(client: QlikClient, space_id: str) -> str:
    """Resolve a space ID to its display name, falling back to the ID on error."""
    if not space_id:
        return space_id
    try:
        response = await client.get(f"/api/v1/spaces/{space_id}")
    except QlikError as exc:
        log.debug("space name lookup failed for %s: %s", space_id, exc)
        return space_id
    record = response.json if isinstance(response.json, dict) else {}
    return str(record.get("name") or space_id)
