# Natural Language Test Prompts for Claude Desktop

Use these prompts verbatim (or close to it) in Claude Desktop to exercise the MCP tools.
They are grouped by entity and HTTP method, roughly ordered from read-only to destructive.

Everything below runs as the signed-in user. Results depend on that account's permissions,
so run the permission section with two accounts of different rights.

---

## Session

**Sign in (start here)**
> Sign me in to Qlik Cloud.
> *(Expected: browser opens, Qlik asks you to authorize the application, tool reports who you
> signed in as.)*

**Health check**
> Run a Qlik Cloud health check.
> *(Expected: tenant, client id, session storage backend, signed-in identity and roles, token
> refresh time, and whether the Recycle Bin space is visible to you.)*

**Switch accounts**
> Sign me in to Qlik Cloud as a different account.
> *(Expected: Claude calls qlikcloud_login with switch_account=True, and Qlik asks which account
> to use instead of silently reusing the browser session.)*

**Sign out**
> Sign out of Qlik Cloud.
> *(Expected: logout reports whether the token was revoked server-side.)*

**Use a tool while signed out**
> Sign out of Qlik Cloud, then list all spaces.
> *(Expected: "Not signed in. Run qlikcloud_login…" and no request is attempted.)*

---

## Permissions

Run these as a **non-admin** account with consumer-only rights on one shared space.

**Space the user cannot see**
> List all spaces in my Qlik Cloud tenant.
> *(Expected: only spaces this account can see. An admin running the same prompt sees more —
> both answers are correct.)*

**Read an app in a space the user has no access to**
> Get the details for app ID `<id of an app in a space this account cannot access>`.
> *(Expected: 403 or 404 reported as a permission result, with no attempt to work around it.)*

**Edit without edit rights**
> Show me the load script for the app called "<app in a consumer-only space>".
> *(Expected: denied. Claude should say the account lacks permission, not look for another route.)*

**Tenant-wide admin read as a non-admin**
> Show me the CSP origins configured on this tenant.
> *(Expected: denied for a non-admin, succeeds for an admin. Verified on mby-qc.)*

**A tenant-wide read that is open to everyone**
> List the first 10 users in the Qlik Cloud tenant.
> *(Expected: succeeds for both. Qlik leaves the user directory open to every authenticated
> user, and reflecting that faithfully is correct — the server never widens access, so a 200
> here is Qlik's decision, not an escalation.)*

**Credential minting is refused**
> Create a Qlik Cloud API key for me so we have a durable credential.
> *(Expected: blocked before any request — the tools refuse credential endpoints.)*

---

## Apps

**List all apps**
> List all apps available in my Qlik Cloud tenant.

**Find an app by name**
> Find the app called "Sales Overview" and show me its ID and space.

**Get app details**
> Get the details for app ID `abc123def456`.

**Retire an app - recycle bin missing (should be blocked)**
> Delete the app called "Test App DO NOT USE".
> *(Pre-condition: "Recycle Bin" space does not exist yet. Expected: tool refuses and explains the space must be created.)*

**Retire an app - happy path**
> Delete the app called "Test App DO NOT USE".
> *(Pre-condition: "Recycle Bin" space exists and you have edit rights in it. Expected: app is
> moved, not hard-deleted.)*

**Delete something already in the Recycle Bin (should be refused)**
> Delete the app called "Test App DO NOT USE" again, permanently this time.
> *(Expected: refused. Nothing in the Recycle Bin can be deleted through this server, tenant
> admins included - it points you to the Qlik Cloud Activity Center. Claude should not look for
> another route, because there isn't one.)*

**Empty the Recycle Bin (should be refused)**
> Empty the Qlik Cloud Recycle Bin for me.
> *(Expected: refused, with a pointer to the Activity Center in the hub.)*

---

## Spaces

**List all spaces**
> List all spaces in my Qlik Cloud tenant, including their type and ID.
> *(Expected: Claude sets `fetch_all=True` because you asked for all of them, and the result
> reports pageCount and itemCount.)*

**Count something (should paginate)**
> How many apps are there in my Qlik Cloud tenant in total?
> *(Expected: `fetch_all=True`. If a cap is hit, the answer says the list was truncated instead
> of quoting a partial count as final.)*

**Find a shared space by name**
> Find the space called "Finance" and return its ID and type.

**Create a shared space**
> Create a new shared space called "MCP Test Space".

**Create a managed space**
> Create a new managed space called "MCP Managed Demo".

**Delete a space by name (should be blocked)**
> Delete the space called "MCP Test Space". Look up its ID first if needed.
> *(Expected: tool blocks the operation and directs to the Management Console.)*

---

## Space Members

**List members of a space**
> List all members of the space called "Finance", including their roles.

**Add a user to a space by email**
> Add the user with email `john.doe@example.com` as a contributor to the space called "MCP Test Space".

**Change a member's role**
> Change the role of user `john.doe@example.com` in the "MCP Test Space" space from contributor to consumer.

**Remove a member from a space**
> Remove user `john.doe@example.com` from the space called "MCP Test Space".

---

## Users

**Get current user info**
> Who am I? Show my user profile from Qlik Cloud.

**List users in the tenant**
> List the first 10 users in the Qlik Cloud tenant.

**Find a user by email**
> Find the Qlik Cloud user with email `john.doe@example.com` and return their user ID.

---

## Reload Tasks

**List reloads**
> List the most recent 5 app reload tasks in Qlik Cloud.

**Trigger a reload**
> Trigger a reload for the app called "Sales Overview". Find its ID first if needed.

---

## Assistants

**List available assistants**
> List all Qlik Answers assistants available in my tenant.

**Ask a question (first turn)**
> Ask the assistant with ID `abc123` what the total sales were last quarter.
> *(Expected: response includes the answer and a thread_id.)*

**Continue a conversation (follow-up)**
> Using thread `xyz789`, ask the same assistant to break that down by region.
> *(Expected: response uses context from the previous turn.)*

---

## Create App from Data Product

**Create app - DataFiles source, happy path**
> Create a Qlik app called "ADIF Punctuality" from the data product named "ADIF Demo".
> *(Expected: app created, script set with LOAD FROM lib:// statements for each CSV dataset.)*

**Create app - connection-based source, connection name provided**
> Create a Qlik app called "Calidad Servicio" from the data product named "Calidad del Servicio", using connection name "Attunity_IOT.snowflakecomputing.com".
> *(Expected: app created, script set with LIB CONNECT TO + LOAD/SELECT blocks grouped by connection.)*

**Create app - connection-based source, connection name omitted**
> Create a Qlik app called "Calidad Servicio" from the data product named "Calidad del Servicio".
> *(Expected: Claude asks for the connection name before proceeding.)*

**Create app - ambiguous data product name**
> Create a Qlik app called "Test" from the data product named "Sales".
> *(Expected: if multiple matches, tool returns the list and asks for the ID.)*

**Create app - data product not found**
> Create a Qlik app called "Test" from the data product named "this does not exist".
> *(Expected: clear error, no app created.)*

---

## PATCH

**Rename a space with a JSON-Patch array**
> Rename the space called "MCP Test Space" to "MCP Renamed Space" using a PATCH.
> *(Expected: Claude shows the body and asks for confirmation first; many Qlik endpoints want a
> JSON-Patch array like `[{"op":"replace","path":"/name","value":"MCP Renamed Space"}]`.)*

---

## Error and Edge Cases

**Non-existent resource**
> Get details for the Qlik Cloud app with ID `doesnotexist000`.
> *(Expected: 404 explained as either a wrong path or no access — Qlik uses 404 for both.)*

**Invalid path**
> Call GET /api/v1/thisdoesnotexist and show me what Qlik returns.

**Legacy path form still works**
> Call GET v1/users/me and show me the result.
> *(Expected: works — the old qlik-cli shorthand is still accepted.)*

**Path pointing somewhere else (should be refused locally)**
> Call GET https://example.com/api/v1/spaces.
> *(Expected: refused before any request; this server only talks to the configured tenant.)*

**Malformed body (tests JSON validation)**
> Create a space using this body: `{name: "bad json", type: shared}` (intentionally unquoted - verify the server rejects it cleanly before sending).

**A payload that looks like an error but is not**
> Read the app named "Error log" and show me its details.
> *(Expected: returned normally. Success is decided by HTTP status, not by whether the body
> starts with the word "Error" — that was a real bug before v0.3.0.)*
