# Cryptic naming patterns in legacy Qlik and QlikView apps

Pattern knowledge narrows a search. It is **never** evidence on its own — a name that looks like a
convention is tier 6 at best. Use these to know what to go looking for, then confirm from a real
source.

## Numbered families

`DATE1`…`DATE5`, `AMT1`…`AMT3`, `FLAG1`, `CODE2`. Almost always a sequence of related events or
amounts on one row, in **business order** rather than alphabetical.

How to resolve: compare them statistically. Event dates in a lifecycle are monotonic — order ≤
required ≤ shipped ≤ invoiced ≤ paid. A field that is always ≥ another by a small lag sits *after*
it. Null rates fall the further down the lifecycle you go, because fewer rows reach the last step.

Do not assume `DATE1` is the earliest. Confirm with `min`/`max` and pairwise comparison.

## Suffixes and prefixes

| Pattern | Usual meaning | Caution |
|---|---|---|
| `_CD`, `_CODE`, `CD_` | a coded value, expects a lookup table | if no lookup exists, the codes may be undocumented forever |
| `_ID`, `ID_`, `_KEY`, `_NR`, `_NUM` | identifier; check the `$key` tag | `_NUM` is sometimes a quantity, not an id |
| `_FLG`, `_FLAG`, `IS_`, `HAS_` | boolean; often `1`/`0`, `Y`/`N`, `S`/`N` in Spanish, `J`/`N` in German | cardinality 2 or 3 confirms; 3 usually means a null-ish third state |
| `_DT`, `_DATE`, `_FEC` (fecha), `_DAT` | a date; check for `$date` in tags | a date stored as **text** will not carry `$date` — a finding worth reporting |
| `_AMT`, `_VAL`, `_IMP` (importe), `_BTR` (Betrag) | monetary amount | currency is almost never in the field name; look for a separate currency field |
| `_QTY`, `_CANT` (cantidad), `_MENGE` | quantity | |
| `_PCT`, `_PORC`, `_RATE` | ratio; check whether stored as `0.15` or `15` | getting this wrong silently breaks every derived measure |
| `_LY`, `_PY`, `_YTD`, `_MTD` | prior-period or accumulated variants | usually *derived*, so the base field is the one to decode first |
| `TMP_`, `AUX`, `_OLD`, `_BAK`, `_V2`, `WRK` | leftovers | strong candidates for dead fields; confirm with cardinality and usage before saying so |

## Financial abbreviations

`COS` / `COGS` cost of sales · `GP` gross profit · `NP` net profit · `GM` gross margin ·
`EBITDA` · `AR` / `AP` receivable / payable · `WC` working capital · `DSO` / `DIO` / `DPO`
days sales outstanding / inventory outstanding / payables outstanding · `FX` exchange rate ·
`YOY` year over year · `VAR` variance (**not** variable) · `BUD` budget · `ACT` actual · `FC`
forecast.

Check the app's own master measures before assuming — an app that defines `€ Costs` and `% GP` is
telling you what its `COS` and `GP` fields mean, which is tier 4 rather than a guess.

## Table names

| Name | Usual role |
|---|---|
| `FACT`, `FACTS`, `F_*`, `FT` | transaction table; check row count is the largest |
| `DIM`, `DIM_*`, `D_*` | dimension/lookup |
| `MASTER`, `MAP_*`, `LOOKUP` | mapping tables, often loaded with `MAPPING LOAD` and then dropped |
| `TMP_*`, `AUX*`, `T_01`, `WORK` | intermediate; sometimes left in the model by accident, which is worth flagging |
| `$Syn…` | Qlik-generated synthetic key table — always a finding, never intentional |
| `$$SysTable`, fields tagged `$system` | engine internals; filter out before counting anything |
| `DATOS`, `DATEN`, `DONNEES` | "data" in Spanish/German/French — tells you the author's language, which sets the convention for your proposals |

A table whose name says nothing but whose row count dwarfs the others is the fact table, whatever
it is called.

## Language signals

Mixed-language models are the norm in European deployments. `DE_PLZ` (German postal code),
`FEC_ALTA` (Spanish "date created"), `KUNDENNR` (German customer number). Two consequences:

1. **The same concept may appear three times under three languages** — `CUST_ID`, `IdCliente`,
   `KUNDENNR`. Detect by comparing cardinality and value overlap, not by name similarity. This is
   one of the most valuable findings you can report, because it usually means a real modelling bug.
2. **Propose names in the app's own language**, taken from existing master item titles. Do not
   translate an app into English because English is your default.

## Match on word boundaries, not substrings

Testing these patterns naively produces nonsense. A substring search for `dat` to find date fields
returned `Datasource`, `Datatype` and `Help.DataSource` — none of them dates. Match a **suffix or a
whole word** (`_DT`, `_DATE`, `^FEC_`, a trailing `Date`), and confirm against `tags` before
reporting anything.

The same trap applies to `VAR` (variance vs variable vs a German `Ware`), `NR` (number vs a name
fragment), and `ID` (identifier vs any word containing "id"). Every pattern hit needs a second,
independent signal before it becomes a claim.

## Value-shape tells

- Cardinality 1 → dead field, or a constant left over from a filter.
- Cardinality 2–3 with `Y`/`N`, `S`/`N`, `1`/`0` → boolean.
- Cardinality equal to row count → an identifier or a timestamp.
- A "date" with cardinality in the tens of thousands and no `$date` tag → probably a timestamp
  stored as text. Report it: it breaks every date function silently.
- Numbers stored as text (thousands separators, currency symbols) → same class of problem.
- Codes like `1, 2, 3, 9, 99` → `9`/`99` are conventionally "unknown"/"other"/"cancelled" in legacy
  systems. **This is folklore, not evidence.** If there is no lookup table, decline.
