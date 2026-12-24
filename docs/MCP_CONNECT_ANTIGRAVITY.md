# Connect Antigravity to the AEOLUS MCP server

For Pallab. How to connect Google Antigravity's agent to the AEOLUS MCP server at `/mcp`,
check that it works, and fix the usual problems.

**No secrets in this file, ever.** `<ACCESS_TOKEN>` is a placeholder. Put a real token only
into your own Antigravity config file, and **never commit a config file that holds a real
token** (see section 4).

The same server was checked by hand with MCP Inspector; that guide is
`docs/postman/MCP_INSPECTOR_GUIDE.md` (Shadman's). This file covers only what is different
for Antigravity.

## 1. What the server offers

| Fact | Value |
|---|---|
| URL (local) | `http://localhost:8000/mcp` |
| URL (Render) | `https://<RENDER_SERVICE>.onrender.com/mcp` (placeholder; filled in at S9) |
| Transport | Streamable HTTP, **stateless** (no `Mcp-Session-Id`), answers are plain JSON |
| Auth | Header `Authorization: Bearer <ACCESS_TOKEN>`: the REST API's **access** token, valid **30 minutes** |
| Protocol versions | initialize handshake `2024-11-05`, `2025-03-26`, `2025-06-18`, `2025-11-25`; sessionless `2026-07-28` |
| Server name | `aeolus` ("AEOLUS wind screening") |

Tools today (all act **only on the logged-in user's data**):

| Tool | What it does | Changes data? |
|---|---|---|
| `list_sites` | Your saved wind-farm sites (same objects as `GET /api/v1/sites`) | no |
| `list_turbine_classes` | Turbine classes `g36`, `g45`, `g62` (same as `GET /api/v1/turbine-classes`) | no |
| `create_site` | Creates a site. Arguments are flat: `lat`, `lon` (required), `name`, `radius`, `count`, `model`, `layout_dir` (snake_case). Bad input → a tool error (`isError: true`) naming the field | **yes** |
| `get_site_resource` (S7) | Wind resource of one of your sites (same values as `GET /api/v1/sites/{id}/resource`, plus `status: "ok"`). Give **either** `site_id` (from `list_sites`) **or** `site_name`: the exact site name, any case (`Cox's Bazar`), or a seeded reference code (`cox_bazar`). No match or several matches → a tool error | no |

Coming later (not on the server yet; the agent will not see them until then):

| Step | Tools |
|---|---|
| S7 (later part) | `estimate_yield` (needs your physics yield service (P3) and ML correction service + `/yield/ml` (P4) merged into `main`) |
| S8 | `search_docs`, `rank_sites` (if you ship `rank_sites`) |

## 2. What was confirmed in Antigravity's docs

Source: <https://antigravity.google/docs/mcp>, read on 2026-12-09. Everything below marked
**(confirmed)** comes from that page. Anything marked **(not confirmed)** was not stated
there: tell Shadman what you actually see.

- **(confirmed)** Remote servers must use the **Streamable HTTP** transport. The legacy
  HTTP+SSE transport and the `httpUrl` / `sseUrl` fields are **not** supported.
- **(confirmed)** Config file: a JSON object with an `mcpServers` map; each key is a server
  id. For a remote server the URL goes in **`serverUrl`** (`url` also works). Custom headers go
  in **`headers`** (an object), sent with every request to `serverUrl`.
- **(confirmed)** Global config file: `~/.gemini/config/mcp_config.json` (applies to all
  projects). Workspace config: `<workspace>/.agents/mcp_config.json` (that workspace only).
  On Windows, `~` is your user folder, so the global file is
  `%USERPROFILE%\.gemini\config\mcp_config.json` **(not confirmed: inferred from `~`)**.
- **(confirmed)** IDE: click **…** at the top of the agent side panel → **MCP Servers** →
  **Manage MCP Servers** → **View raw config** to open and edit the file.
- **(confirmed)** Optional per-server key `timeoutSeconds`. Default: Antigravity waits up to
  5 minutes to connect and list tools, and up to 3 minutes per tool call.
- **(confirmed)** By default MCP tools run in **Ask** mode: Antigravity asks you to approve
  each tool call. Per-server keys `enabledTools` / `disabledTools` (lists of tool names) and
  `disabled` exist; we do not need them.
- **(confirmed)** Antigravity supports OAuth 2.0 (PKCE, dynamic client registration) for
  remote servers that offer it. **AEOLUS does not offer OAuth**; we use a static header.
- **(not confirmed)** Which MCP protocol version Antigravity sends. The server accepts all
  versions listed in section 1, so this should not matter.
- **(not confirmed)** Whether Antigravity starts OAuth discovery when the server answers 401
  (MCP Inspector does; see section 7).
- **(not confirmed)** The exact button to reload after editing the file in the IDE. The docs
  describe a per-server **Restart** action ("reconnect and reload the server") in the app's
  MCP Servers list, and `/mcp` in the Antigravity CLI reloads the configuration.

## 3. Get a fresh access token

Tokens last **30 minutes**. Get a new one whenever the old one has expired.

**Option A — Postman (easiest):** select the **AEOLUS local** environment (fill
`adminEmail` / `adminPassword` there once, never in the collection file), send
**Authentication / Login**. Its test script saves the token in the environment variable
`accessToken`. Copy its *current value*: that is your `<ACCESS_TOKEN>`.

**Option B — the login endpoint directly:** `POST /api/v1/auth/login` with body
`{"email": "<EMAIL>", "password": "<PASSWORD>"}`. The response holds `accessToken`,
`refreshToken`, `tokenType` and `expiresIn` (seconds). PowerShell, without typing the password
into the command (it is asked for):

```powershell
$cred = Get-Credential -Message "AEOLUS login"
$body = @{ email = $cred.UserName; password = $cred.GetNetworkCredential().Password } | ConvertTo-Json
(Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/v1/auth/login -ContentType application/json -Body $body).accessToken | Set-Clipboard
```

The token is now on your clipboard.

Use the **access** token, not the refresh token: a refresh token sent as `Bearer` gets
401 `INVALID_TOKEN`. A token from your local API does not work on Render (and the reverse)
unless both use the same signing secret.

## 4. Add the server to Antigravity

Use the **global** config file (`~/.gemini/config/mcp_config.json`), not the workspace file
`.agents/mcp_config.json`: the workspace file would sit inside this repo, and `.agents/` is
**not** in `.gitignore`, so a real token could be committed by accident.

Open the file (IDE: **…** → **MCP Servers** → **Manage MCP Servers** → **View raw config**)
and add the `aeolus-local` entry inside `mcpServers` (keep any servers already there):

```json
{
  "mcpServers": {
    "aeolus-local": {
      "serverUrl": "http://localhost:8000/mcp",
      "headers": {
        "Authorization": "Bearer <ACCESS_TOKEN>"
      }
    }
  }
}
```

Replace `<ACCESS_TOKEN>` with the token from section 3 (keep the word `Bearer` and one
space). Save the file. Then reload the server: **Restart** on `aeolus-local` in the MCP
Servers list, or toggle it off and on **(exact UI not confirmed)**.

For Render, add a second entry the same way, e.g. `aeolus-render` with
`"serverUrl": "https://<RENDER_SERVICE>.onrender.com/mcp"` and a token from Login **against
Render**. Optionally add `"timeoutSeconds": 120` if a cold start makes the first connect
slow (the 5-minute default is already long).

Every 30 minutes the token expires: get a new one (section 3), paste it into the file,
restart the server. When you stop testing, replace the token with `<ACCESS_TOKEN>` again.

**Never commit** a `mcp_config.json` that holds a real token. Never paste a token into a
chat, an issue or a pull request.

## 5. Check that it works

1. The API is running (`docker compose up --build`) and
   `http://localhost:8000/health` answers 200. For Render, open `/health` first and wait for
   200 (it sleeps when idle).
2. Optional but recommended for the prompts below: the 10 Bangladesh sample sites for the
   admin (creates a site named **"Cox's Bazar"**; safe to run twice):

   ```powershell
   docker compose exec api python -m app.cli seed-sites
   ```

3. In the MCP Servers list `aeolus-local` shows as connected / enabled with **4 tools**:
   `list_sites`, `list_turbine_classes`, `create_site`, `get_site_resource` (`estimate_yield`
   and the S8 tools come later). If it shows an
   error, see section 7.

## 6. Three test prompts

Type these to the Antigravity agent. Approve the tool call when it asks (Ask mode).

| # | Prompt | Expected (today) | Expected (once `estimate_yield` ships) |
|---|---|---|---|
| 1 | `list the sites` | The agent calls `list_sites` and lists your sites by name (e.g. the 10 seeded ones, including "Cox's Bazar"). Result: `status` `ok`, `count` = number of sites. If you have no sites, it says so (`count` 0). | Same |
| 2 | `show the resource for cox_bazar` | The agent calls `get_site_resource` (with `site_name` `cox_bazar` or `Cox's Bazar`, or with the `site_id` it found via `list_sites`) and reports for the "Cox's Bazar" site: mean wind speed ≈ 4.31 m/s, Weibull k ≈ 2.15 (A ≈ 4.84 m/s), the matched reference `cox_bazar`, plus the disclaimer "demo screening data, not bankable". Needs `seed-sites`; without it the tool error says the site does not exist and the agent must say so, not invent values. | Same |
| 3 | `estimate the yield for cox_bazar` | **No such tool yet.** The agent says there is no yield tool and gives **no yield numbers** (it may show the wind resource from `get_site_resource`, but no AEP or capacity factor). | The agent calls `estimate_yield`: physics AEP (MWh) and capacity factor, the ML-corrected capacity factor, and the caveat that the ML value is an upper-range scenario learned from US sites on a small demo dataset. |

If the agent answers #3 with AEP or capacity-factor numbers today, or #2 with numbers that differ from the tool result, that is a failure (it invented them):
report it to Shadman with the agent's answer. If a tool returns `status` `not_available`, the
agent must repeat the reason, not make up values.

Do **not** use a prompt that creates a site unless you mean it: `create_site` changes data.

## 7. Troubleshooting

The real reason for a 401 is in the response body: `{"error": {"code": ..., "message": ...}}`,
with the header `WWW-Authenticate: Bearer`.

| Symptom | Cause | Fix |
|---|---|---|
| 401 `NOT_AUTHENTICATED` | No `Authorization` header, or it is not `Bearer <token>` | Check `headers` in the config: key `Authorization`, value starts with `Bearer ` |
| 401 `INVALID_TOKEN` | Garbage or cut-off token, the **refresh** token instead of the access token, a token from the other server (local vs Render), or the user was deactivated | Log in again on the same server and copy `accessToken` |
| 401 `TOKEN_EXPIRED` | The token is older than 30 minutes | New token (section 3), paste, restart the server |
| An OAuth / sign-in / "client registration" error, a browser window asking to authorize, or 404s for `/.well-known/oauth-...` or `/register` | The server answered 401 and the client then tried OAuth, which AEOLUS does not have (MCP Inspector does exactly this; whether Antigravity does is **not confirmed**) | Not an OAuth problem: the token is missing, wrong or expired. Fix the header (rows above) and restart. Do not set `oauth` or `authProviderType` for AEOLUS |
| Error about `httpUrl` / `sseUrl`, or no connection with `"type": "sse"` | Antigravity does not support the legacy SSE transport | Use `serverUrl` (Streamable HTTP) as in section 4 |
| 404 or 307 | Wrong path (`/mcp/`, `/api/v1/mcp`) | Use exactly `/mcp` |
| Connection refused | API not running, or wrong port | `docker compose ps`; open `http://localhost:8000/health` |
| Render: first connect is slow or times out | Free plan sleeps when idle; the first request wakes it | Open `GET /health` first and wait for 200, then restart the server in Antigravity |
| 500, log line "Task group is not initialized" | The MCP session manager did not start (old image or the app started without its lifespan) | `docker compose up --build`; check `docker compose logs api`; tell Shadman |
| Only some tools, or old tools | Old image or another branch running | `docker compose up --build`; check the branch |
| Agent never calls a tool | Tool calls waiting for approval (Ask mode), or the server is disabled | Approve the call; check the server is enabled in the MCP Servers list |

Still stuck: check the same token works in Postman (**Shadman - tests / MCP - List Tools**,
with `accessToken` set). If Postman works and Antigravity does not, send Shadman the error
text (without the token).

## 8. What pytest covers

`tests/test_mcp_antigravity.py` checks that this file has no token or password, that the
config block above parses and has the expected keys and the placeholder, and replays the
request sequence any remote MCP client sends (initialize → `notifications/initialized` →
`tools/list` → `tools/call list_sites`) for every handshake version. Run everything with:

```powershell
docker compose run --rm api pytest
```

## 9. Site design update (appended 2026-12-18): 14 tools, seven new

The AI site-design feature adds six tools to `http://localhost:8000/mcp`. **The server now lists
14 tools**: the 7 above plus `suggest_site_locations`, `check_location` (added 2026-12-24), `suggest_site_changes`,
`create_best_site`, `create_site_variant`, `merge_sites`, `propose_delete_site`. Earlier sections
were written for 4 and 7 tools; nothing above was changed.

Rules (the same as the chat assistant, `docs/api/site-design.md`):
- They never change or delete an existing site. `create_best_site`, `create_site_variant`
  ("edit" = a new copy with changes) and `merge_sites` make NEW sites marked `origin: assistant`;
  `create_site` from an MCP client is now marked `assistant` too.
- `propose_delete_site` only proposes, and only for sites the assistant made (a user or sample
  site gives `SITE_PROTECTED`). There is deliberately **no** tool to apply a proposal: the user
  applies it in the AEOLUS app or with `POST /api/v1/site-design/proposals/apply`.
- `suggest_site_locations`, `check_location` and `suggest_site_changes` are read-only.

In Antigravity, ask for example:

- "Suggest the best locations for a new wind site in the Bay of Bengal."
- "Create the best site in the Bay of Bengal."
- "Make a copy of Cox's Bazar with g62 turbines." (a new site; Cox's Bazar is not changed)
