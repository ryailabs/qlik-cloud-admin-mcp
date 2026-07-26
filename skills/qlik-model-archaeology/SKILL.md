---
name: qlik-model-archaeology
description: Make an unintelligible Qlik Cloud app intelligible. Maps a data model, decodes cryptic field and table names (DATE3, COS, a table called Facts) from glossary, lineage, script and usage evidence, and documents or annotates the findings. Use when someone asks what an app or a field actually means, why a data model is a mess, which fields are undocumented or dead, or asks for a data dictionary for a Qlik app.
---

# Qlik model archaeology

Legacy Qlik apps carry field names like `DATE3`, `COS`, `STATUS` and tables called `FACTS` or
`AUX1`. The person who built them left years ago. This skill recovers what they mean, using
evidence that is already in the tenant, and refuses to guess when the evidence is not there.

**The core discipline: retrieved beats inferred, and the user must always be able to tell which
one they just got.** An answer citing a verified glossary term is worth far more than a confident
paragraph of pattern-matching, and presenting the two the same way destroys the value of both.

## Before anything else

1. **Identify the app** and confirm it with the user. Ask for a name or id; do not archaeologise
   the wrong app. Get the id from `qlikcloud_get("/api/v1/items", params...)` or a pasted URL.
2. **Everything runs as the signed-in Qlik Cloud user**, with exactly their permissions. If a call
   returns 403 or 404, that is the answer: the user lacks access. Report it as a permission
   result and never look for a workaround.
3. If the user is not signed in, `qlikcloud_login`. To act as a different account,
   `qlikcloud_login(switch_account=True)`.

**`qlikcloud_get` is the read tool, and it always exists** — every recipe here goes through
it. Some clients load tool schemas on demand, so it may not appear in a list of visible tools
and a keyword search for it may come back empty. **That is not evidence it is missing.** Look
it up by its exact name, or simply call it. Only an error returned by an actual call tells you
anything; never announce to the user that this server has no way to read data, and never fall
back to asking them to paste a data model in by hand before you have tried the call.

## Stage 1 — Triage (fast, read-only, no confirmation needed)

**If Qlik's own MCP server is connected, get the inventory from it.** One `describe_app` call
returns the tables and fields, and re-deriving that here would spend several calls to arrive
where you already are. Use it, then spend your calls on Stage 2, which is the part it cannot do.

Only when Qlik's server is absent — or when it returns nothing, which is what a QlikView
document or a Data-Manager-locked app does — fall back to
`qlikcloud_get("/api/v1/apps/{id}/data/metadata")`. That returns every table and every field with
cardinality, tags, source tables and comments in a single call. See `references/api-recipes.md`
for the response shape.

Either way, **do not stop at the inventory**. Restating the field list is not archaeology, and
the user can already get it from Qlik. What follows is the value:

Report, in this order:

1. **The headline: "N of M fields have no human explanation anywhere in this app."** Compute it,
   lead with it. It is deterministic, needs no inference, and is instantly legible to someone who
   has never seen Qlik.
2. Scale — tables, fields, rows.
3. Structural problems — synthetic keys (`$Syn` tables), loose tables, island groups (tables that
   share no key with the rest), tables with no key at all.
4. Dead weight — fields with cardinality 1, fields that are 100% null, fields loaded and used
   nowhere.
5. Suspicious naming — numbered families (`DATE1`…`DATE5`), opaque abbreviations, the same
   concept under several names, mixed languages.

Offer a Mermaid diagram of the model when there are few enough tables to stay legible.

## Stage 2 — Decode a field (the real work)

Follow `references/evidence-tiers.md`. In short:

1. **Glossary first.** Search terms by name *and by abbreviation* — `abbreviation` is a direct
   decoder for short cryptic names (`SKU`, `PC`, `SC`). A `verified` match is authoritative: quote
   it, cite it, stop. Do not "improve" it with inference. Expect few hits — on a real tenant only a
   handful of terms are verified or carry an abbreviation — so treat an empty result as normal and
   move on rather than reporting it as a problem.
2. **Source provenance.** `data/lineage` gives the original SQL, including source schema, table
   and column names — often the real name survives upstream even when the app mangled it.
3. **The script.** `LOAD … AS <field>`, the surrounding comment, the tab name.
4. **Human labels in the app.** Master dimension labels, and the titles of charts the field
   appears in. Expect thin coverage; measured at 4–12% on real apps.
5. **Structure.** Engine/metadata tags (`$key`, `$date`, `$numeric`), cardinality, primary-key and
   nullable flags from the dataset schema.
6. **Statistics.** Relationships between fields — `DATE3` always ≥ `DATE1` by 2–5 days suggests a
   downstream event date.

**Every answer states its tier and its source.** "Glossary term *Standard Cost* (verified,
steward: …)" and "inferred from a 2–5 day lag against OrderDate" are different claims and must
read differently.

**When tiers 5–6 are all you have, say you cannot determine it.** Name what you ruled out, and
name the steward to ask. *"`STATUS` holds 1, 2, 3, 9 and 99 with no lookup table; I cannot tell
you what they mean"* is a correct, valuable answer. A plausible invention is not.

## Stage 3 — Propose, never write silently

For a bulk pass, produce a table: field, proposed name, tier, evidence, confidence. Then stop and
let the user edit it. The user is the approver; you do the labour.

**Match the app's own conventions, harvested not assumed.** Read existing master item titles
first: if measures are labelled `€ GP Var` and `% Entregas Tardías`, then Spanish and `€`/`%`/`#`
prefixes are the house style and `Total Sales Amount` is wrong. Language, casing and punctuation
all come from the app, not from your defaults.

## Stage 4 — Write back (only on explicit confirmation)

Writing tools may not be installed yet — check what is available and do not promise what is not
there (`references/api-recipes.md` lists what exists today). When they are:

- Show the exact diff before applying anything.
- Never overwrite a load script; append a new tab. The first tab must keep its locale `SET`
  statements.
- Renaming a field breaks every chart that references it. Warn, list the affected objects, and
  make renaming opt-in.
- A read-only user gets a permission result and nothing is written. That is correct behaviour.

## Stage 5 — Document

A data dictionary is the deliverable people keep: model diagram, table and field inventory,
meanings **with tier and provenance**, and an explicit list of open questions with stewards to ask.
Publish it as an artifact when the user wants something shareable.

## Hard rules

- **Never claim to have validated a glossary definition against the data.** A definition like
  *"gross values, not accounting margin"* is intent; a column of numbers can neither confirm nor
  refute it. Attribute it, do not verify it.
- **Never treat a glossary term as authoritative just because it exists.** Weight `verified` above
  `draft`, and read the prose — real tenants contain terms whose description is literally
  placeholder text.
- **Never present a link as a definition.** Glossary links point at whole apps or datasets, not at
  fields, and they do not update when a term is edited. A link is provenance, not a mapping.
- **Never invent a lineage relationship.** There is no app-to-app lineage API. If you guess which
  app produced a QVD by searching scripts, label it a guess.
- **QlikView documents cannot be read.** A `.qvw` served by the legacy engine exposes no data
  model, no script, no objects — which is why the Hub shows nothing either. Say so, and say the
  fix is converting it to a Qlik Sense app. Do not attempt workarounds.
- **Nothing in the Recycle Bin can be deleted through this server**, tenant admins included. If
  asked, point to the Qlik Cloud Activity Center.

## Working alongside Qlik's own MCP server

If both are connected, prefer **Qlik's** tools for anything about what the app *contains* —
`describe_app`, listing fields and sheets, building charts, dataset profiling, selections,
glossary term CRUD. They are one call where this server would take several, and duplicating them
wastes the user's time and tokens.

Prefer **this** server for what the app *means*: evidence that lives outside the app. Lineage
SQL naming the real source column, a glossary `abbreviation` that decodes a short name, a data
product describing what a dataset is, a semantic type or quality rule from Data Integration.
Fusing those, ranking them by tier, and refusing when they run out is the work Qlik's tools do
not do.

The division in one line: **Qlik's server describes the app, this one explains it.** So do not
re-derive the field list here, and do not stop once you have it — a restated inventory is the one
answer the user could already get without you. Where a workflow ends in creating glossary terms,
propose the terms here and let Qlik's server create them.

## References

- `references/evidence-tiers.md` — the six tiers, how to cite each, worked examples
- `references/api-recipes.md` — verified endpoints and response shapes, and what is known not to
  work
- `references/cryptic-patterns.md` — naming conventions in legacy Qlik and QlikView apps
