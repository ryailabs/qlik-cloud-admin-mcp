# Evidence tiers

Rank every source by how much it *constrains* an answer. State the tier and the source with each
claim, so a reader can tell a quoted fact from a statistical hunch.

| Tier | Source | Nature | How to phrase it |
|---|---|---|---|
| 1 | Glossary `abbreviation` + `verified` description | Authoritative, human, deterministic | "Glossary term **Standard Cost** (`SC`, verified, steward X) defines this as …" |
| 2 | Source column name / SQL from `data/lineage` | Factual provenance | "Loaded from `WAREHOUSE.QLIK.OrderDetails` as column `COS`" |
| 3 | Script `AS` alias, comment, tab name | The author's own intent | "The script loads it as `COS` on a tab named *FT* with the comment …" |
| 4 | Master dimension label; titles of charts using the field | Human, but indirect | "Used in a chart titled *Categorías Más Afectadas* as dimension **Category**" |
| 5 | Tags (`$key`, `$date`), cardinality, `primaryKey`/`nullable`/`sensitive` | Structural — constrains *type*, never *meaning* | "It is an integer key with 117 distinct values across two tables" |
| 6 | Statistical relationships between fields | Suggestive only | "Always 2–5 days after `OrderDate`, which is consistent with a shipment date" |

## Rules

**A tier-1 hit short-circuits everything.** Quote it, cite it, stop. Do not append your own
inference to a verified definition — it dilutes the only authoritative thing you have.

**Tier 5 can never supply meaning on its own.** Knowing `DATE3` is a date tells you nothing about
*which* date. Saying "it's a date field" as though it were an answer is the most common failure.

**Tiers 5–6 alone → decline.** Report what the field is structurally, what you ruled out, and who
to ask. Use the glossary `stewards` field for that name.

**Combine tiers explicitly, and say so.** "Tier 2 places it in the order-line table; tier 6 shows a
2–5 day lag after the order date; together these suggest a shipment date, at medium confidence."

**Confidence follows the tier, not your fluency.** A well-written paragraph built from tier 6 is
still tier 6.

## Worked examples

### `COS` — resolvable, tier 1 + 2

- Tier 1: glossary has no `COS`, but master measures in the app include `€ Costs`.
- Tier 2: `data/lineage` shows `SQL SELECT "COS","Discount","GP",… FROM "…"."QLIK"."OrderDetails"`.
- Tier 5: `$numeric`, cardinality 148,672, lives only in `OrderDetails`.

> **Cost of sales**, per order line. The app's own master measure `€ Costs` uses it, and it is
> loaded from the `OrderDetails` table of the AdventureWorks warehouse. Confidence: high.

Note what is *not* claimed: whether it includes freight, or is net of discounts. If that matters,
say the glossary does not define it and name a steward.

### `STATUS` — correctly refused

- Tier 5: integer, five distinct values (1, 2, 3, 9, 99).
- Tier 6: nothing correlates usefully.
- No glossary term, no lookup table, no chart labels it.

> I cannot tell you what `STATUS` means. It holds five integer codes (1, 2, 3, 9, 99) with no
> lookup table in the model, no glossary term, and no chart that labels it. The 9/99 pattern often
> marks "unknown"/"cancelled" in legacy systems, but that is a guess I would not build on. The
> steward for this app's glossary is X — they are the fastest route to a real answer.

This is a *good* answer. Resist the pull to rank the possibilities as though the ranking were
information.

### `DATE3` — partial, honest

- Tier 3: script loads it with no alias and no comment.
- Tier 4: no chart labels it.
- Tier 6: always ≥ `DATE1`, typically by 2–5 days; never null when `Status` is 3.

> Probably a fulfilment-side date — shipment or delivery. It is always 2–5 days after `DATE1`
> (the order date) and is only populated when `STATUS` is 3. That pattern fits "shipped", but
> nothing in the app, its glossary, or its lineage says so. Medium-low confidence; I would confirm
> before renaming it.

## Glossary specifics

- Match on **both** `name` and `abbreviation`. Abbreviation is the high-value field for cryptic
  names and is easy to overlook.
- **Expect it to be thin.** Measured on a real tenant: 6 glossaries, 108 terms, but only **4
  verified** and only **3 abbreviations** in total. So tier 1 resolves a small minority of fields.
  That is not a reason to skip it — when it hits, it ends the question — but do not present the
  glossary as a solution to the whole app, and do not let an empty result read as failure.
- `status.type` is `verified` or `draft`. Weight accordingly, and say which one you used.
- `links[]` point at **apps and datasets**, never fields or master items, and they do **not** update
  when a term is edited. Treat a link as "this term was associated with this app once" — useful for
  narrowing which glossary is relevant, never as a field mapping.
- Descriptions state *intent* ("gross values, not accounting margin"). This is exactly the knowledge
  missing from the app, and it is also unfalsifiable against data. Attribute it; never say you
  verified it.
- Glossaries contain junk. A term whose description reads like placeholder text is not evidence,
  whatever its status.
