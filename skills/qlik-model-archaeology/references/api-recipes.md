# API recipes

Every path here was verified live against a Qlik Cloud tenant. Call them with `qlikcloud_get`,
which resolves paths against the configured tenant and returns pretty-printed JSON.

Prefer a purpose-built tool if one is installed (`qlikmodel_*`); fall back to these paths.

## Find the app

```
qlikcloud_get("/api/v1/items", params={"resourceType": "app", "name": "<partial>"})
qlikcloud_get("/api/v1/apps/{appId}")
```

An app in a **personal space does not appear in `/api/v1/items` at all** — look it up by id.

## The one call that does most of the triage

```
qlikcloud_get("/api/v1/apps/{appId}/data/metadata")
```

Returns:

| Key | Contents |
|---|---|
| `tables[]` | `name`, `no_of_rows`, `no_of_fields`, `no_of_key_fields`, `byte_size`, `comment`, `is_loose`, `is_semantic`, `is_system` |
| `fields[]` | `name`, `cardinal`, `total_count`, `tags`, `src_tables`, `comment`, `byte_size`, `is_hidden`, `is_system`, `is_numeric`, `is_semantic` |
| also | `has_section_access`, `is_direct_query_mode`, `usage`, `reload_meta` |

How to read it:

- **The association graph**: a field whose `src_tables` has more than one entry, with `$key` in
  `tags`, joins those tables. That is the model map — no engine session needed.
- **Islands**: group tables by shared key fields; any group not connected to the largest one is an
  island.
- **Synthetic keys**: tables named `$Syn…`. There is no `is_synthetic` flag. Filter out `$$SysTable`
  and fields tagged `$system` / `$hidden` before counting anything.
- **Dead fields**: `cardinal` of 1, or `total_count` of 0 with no `$key` tag.
- **Careful**: a key field spanning tables can report `total_count: 0` while `cardinal` is
  populated. Never divide by `total_count` unguarded.
- `comment` exists per field and per table but is almost always empty. Say so rather than implying
  the app is documented.

## Where the data came from

```
qlikcloud_get("/api/v1/apps/{appId}/data/lineage")
```

A list of `{discriminator, statement}`:

- **SQL source** — `statement` holds the whole query, e.g.
  `SQL SELECT "COS","Discount","GP","OrderID" FROM "WAREHOUSE"."QLIK"."OrderDetails"`. Source
  system, schema, table and **column names**. This is tier-2 evidence; use it heavily.
- **QVD source** — `statement` is empty, `discriminator` is the original file path such as
  `…\consumer goods example\customer metrics.qvd`. The file name is the only evidence, and there is
  no link to the app that produced it.

## Glossary — the best decoder available

```
qlikcloud_get("/api/v1/glossaries", params={"limit": 50})
qlikcloud_get("/api/v1/glossaries/{glossaryId}/terms", params={"limit": 100})
qlikcloud_get("/api/v1/glossaries/{glossaryId}/terms/{termId}/links")
```

Terms carry `name`, `description`, **`abbreviation`**, `status` (`verified` / `draft`), `stewards`,
`categoryId`, `tags`. **Search both `name` and `abbreviation`** — abbreviation is what decodes
`SKU`, `PC`, `SC`, and by extension `COS`-style names.

A tenant usually has several glossaries, some empty and some titled `Untitled`. Scan them all
before concluding a term does not exist.

## Data products and datasets

```
qlikcloud_get("/api/v1/items", params={"resourceType": "dataproduct", "limit": 20})
qlikcloud_get("/api/data-governance/data-products/{id}")
qlikcloud_get("/api/data-governance/data-sets/{datasetId}")
```

- Data product: `description`, `readMe`, `glossaryIds`, `quality` (e.g.
  `{validity, completeness}`), `datasetIds`, `keyContacts`.
- Dataset: `schema.dataFields[]` with `name`, `dataType`, `tags`, **`primaryKey`**, **`nullable`**,
  **`sensitive`**, `encrypted`, `orphan`; plus `classifications`, `description`, and `operational`
  (`rowCount`, `lastLoadTime`).

In practice `readMe` is often the untouched placeholder and `glossaryIds` is often empty. Report
absence plainly instead of implying governance exists.

## Pagination

`qlikcloud_get` takes `fetch_all=True` and `max_pages`. Use it whenever the user asks for "all"
of something, and pass on the `truncated` flag rather than presenting a partial list as complete.

## Known not to work

Do not retry these; they fail by design or are absent:

| Path | Result |
|---|---|
| `/api/v1/lineage-graphs/nodes/{qri}/…` and friends | **404 Handler Not Found.** There is no app-to-app lineage graph to traverse |
| `/api/v1/data-sets`, `/api/v1/data-assets` | 404 — use `/api/data-governance/data-sets/{id}` |
| `GET /api/data-governance/data-products` (collection) | **405** — enumerate via `/api/v1/items?resourceType=dataproduct` |
| `/api/v1/licenses/overview`, `/api/v1/roles`, `/api/v1/encryption/keyproviders` | 403 for everyone, admins included — the token carries only the `user_default` scope. Use the Management Console |
| `/api/v1/api-keys`, `/api/v1/oauth-clients`, `/oauth/*` | Refused locally before any request. Credentials cannot be minted through this server |

## A QlikView document

A `.qvw` hosted in Qlik Cloud has a normal app record over REST, but **its data model, script and
objects are unreachable** — it is served by the legacy QlikView engine, which speaks a different
protocol. `data/metadata` and `data/lineage` will not give you a model.

Tell the user plainly: converting it to a Qlik Sense app is the only route, and this is also why
the Hub's data model viewer shows nothing for it.

## Not available yet

The engine-backed capabilities are specified but may not be installed. **Check the tool list before
promising any of these**, and never describe them as done:

- harvesting chart definitions and master item labels
- creating master dimensions and measures
- writing `BusinessVocabulary` to teach Insight Advisor the app's language
- sampling field values

Field cardinality, tags and the association graph do **not** need them — `data/metadata` covers
that over REST.
