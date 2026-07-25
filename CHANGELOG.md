# Changelog

## v0.4.0 - 2026-07-25

### Breaking
- **The generic write verbs are gone.** `qlikcloud_post`, `qlikcloud_put` and `qlikcloud_patch`
  were removed. An unrestricted write verb pointed at a whole tenant is a large blast radius in
  exchange for very little that a purpose-built tool cannot do better, and a purpose-built tool
  can state what it is about to change and ask first. The HTTP client keeps its post/put/patch
  methods — the governed Recycle Bin move is a PUT — but nothing reaches them from a prompt
  except through a tool that governs the operation.
- `qlikcloud_create_app_from_data_product` was removed: Qlik's own MCP server covers app
  creation, and there is no reason to carry a second implementation. Its script builders survive
  as `qlik_admin_mcp/scripting.py`, still tested, because the specced authoring tools generate
  scripts too and `QLIK_MAIN_TAB` is a rule that outlives whatever calls it.

Six tools remain: `qlikcloud_login`, `qlikcloud_logout`, `qlikcloud_health`, `qlikcloud_get`,
`qlikcloud_delete`, `qlikcloud_assistant_chat`.

### Changed
- `qlikcloud_get` now describes itself as the read tool — metadata, data model, lineage,
  glossary, spaces, users — rather than as "send a GET request". A client that loads tool schemas
  on demand searched this server, matched `qlikcloud_patch` and not `qlikcloud_get`, and a model
  reported to the user that the server had no way to read anything while the read tool was
  registered and working. Ten tools became six and the advertised description budget fell by
  35%, which is the structural half of the same fix.

### Added
- `scripts/package_skill.sh` — packages `skills/<name>/` for upload. Claude Desktop and claude.ai
  read skills from the signed-in account, not from disk, so distributing one there means
  uploading a zip. Claude Code is the exception and reads `~/.claude/skills` directly.

## v0.3.0 - 2026-07-25

### Breaking
- **Each user now acts as themselves.** Authentication is OAuth2 authorization code + PKCE:
  you sign in to Qlik Cloud in your browser and the server uses your identity. It no longer
  runs as a tenant admin, so every call is bounded by your own permissions. Non-admin users
  will see narrower results than v0.2.0 returned, which is the intent of the change.
- `QLIK_API_KEY` is no longer read. Set `QLIK_OAUTH_CLIENT_ID` instead. There is no client
  secret: the OAuth client is public, so nothing distributed to users can mint a token for
  another identity.
- qlik-cli is no longer used or required. The server calls the Qlik Cloud REST API directly.
- `QLIK_TENANT_URL` is now required for all tools, not just the data-product tool.
- API paths are now written as `/api/v1/...`. The old `v1/...` form still works.

### Added
- `qlikcloud_login` / `qlikcloud_logout` - browser sign-in, sign-out with server-side token
  revocation, and account switching. The refresh token is stored in the OS keychain, with a
  0600 file fallback where no keychain is available.
- `qlikcloud_login(switch_account=True)` asks Qlik to re-authenticate rather than reusing the
  browser's current session, so you can sign in as somebody else without clearing cookies.
- `scripts/permission_check.py` - the two-account check that proves a non-admin cannot exceed
  their permissions through this server. Run against a real tenant; see `specs/080` section 13.
- `qlikcloud_health` - reports the tenant, signed-in identity and roles, session storage
  backend, token expiry, and whether the Recycle Bin space is visible to you. Run it first
  when something looks wrong.
- `qlikcloud_patch` for JSON-Patch and partial updates.
- The Recycle Bin is now a one-way door: anything already in it is refused, for every user
  and for tenant admins alike. Emptying it is done in the Qlik Cloud Activity Center. No
  tool in this server can delete anything permanently.
- `fetch_all` / `max_pages` on `qlikcloud_get` to follow `links.next`, with explicit
  `truncated` / `truncatedReason` reporting instead of silently short lists.
- Retry policy for rate limits and transient failures, honouring `Retry-After`. 5xx responses
  are retried for GET only, since a mutation may already have been applied.
- Credential endpoints (`/oauth/*`, `/api/v1/api-keys`, `/api/v1/oauth-clients`,
  `/api/v1/oauth-tokens`, `/api/v1/csrf-token`) are refused by the tools before a request is
  sent, so a durable credential cannot be minted through this server.
- Unit test suite (`uv run pytest`) covering auth, retries, pagination, governance wording,
  and script generation. No network access required.

### Changed
- Split into a package (`qlik_admin_mcp/`); `server.py` is now just the entrypoint.
- Errors are typed and carry HTTP status, Qlik error code, and request id. A 403 is reported
  as a permission result, not as something to retry or work around.
- Misconfiguration no longer exits the process: the server starts and explains what is missing
  on the first tool call, instead of appearing as a dead connector.

### Fixed
- A successful response whose body began with "Error" was reported as a failure.
- No retry on rate limits meant a single 429 failed the whole operation.
- `_build_csv_format` emitted a charset only for codepage 65001 and silently dropped every
  other codepage, so generated LOAD statements for ISO-8859-1 files (codepage 28591) had no
  charset and Qlik fell back to ANSI. Codepages now map to `utf8`, `unicode`, `ansi`, or an
  explicit `codepage is N`.

---

## v0.2.0 - 2026-04-01

### Added
- `qlikcloud_create_app_from_data_product` - creates a Qlik app with a load script generated
  directly from Data Product metadata. Fetches dataset schemas from the data-governance API,
  resolves source paths and field lists, and sets the script via the apps REST API. No Data
  Manager involvement. Supported source types: DataFiles (CSV/delimited). Other source types
  produce `// TODO` placeholders.
- `QLIK_TENANT_URL` env var (required by the above tool).
- `qlikcloud_assistant_chat` - query a Qlik Answers assistant with conversation context.
  Creates a thread on the first call; pass the returned `thread_id` to continue the conversation.

### Changed
- Generic REST tools (`qlikcloud_get`, `qlikcloud_post`, `qlikcloud_put`) now include explicit
  fallback language in their descriptions so Claude prefers the official Qlik MCP Server for
  analytics operations when both servers are connected.
- Setup step 7 added to README: system prompt recommendation for dual-MCP setups.
- `mcp-config-example.json` updated to use `uv` instead of a direct Python path.

---

## v0.1.0 - 2026-03-31

Initial release.

### Added
- `qlikcloud_get` / `qlikcloud_post` / `qlikcloud_put` - generic REST tools for any Qlik
  Cloud API endpoint via `qlik raw`.
- `qlikcloud_delete` - governance-aware delete. Apps, automations, and data files are moved
  to a "Recycle Bin" shared space instead of being hard-deleted. Space deletion is blocked.
- Recycle Bin pattern documented in README with setup instructions.
- `uv`-based packaging and distribution.
- `.env` / `QLIK_API_KEY` support with fallback to qlik-cli context credentials.
