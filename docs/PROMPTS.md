# Prompt registry

Prompts live in the gateway, versioned, instead of in application code. A client either
fetches a version and renders it itself, or names it in a chat request and lets the
gateway render it. Each request's ledger row records the prompt's name and version, so
cost, latency and errors can be compared across versions.

## Versions and labels

- **A version is immutable.** It is a list of messages (`system`, `developer`, `user`,
  `assistant`) whose text may contain `{{variable}}` placeholders. Saving creates the
  next version number, and versions are never edited or deleted. A database trigger
  refuses any `UPDATE` or `DELETE` (`migrations/0004_prompts.sql`).
- **A label is a movable pointer**, such as `production` or `staging`, to one version.
  - **Roll forward:** move `production` to a newer version.
  - **Roll back:** move it to an older one.
- **Pinning and following.** A request that names a version is pinned: label moves
  never change it. A request that names a label follows it. A request that names
  neither uses `production`.
- **How fast a label move takes effect.** Gateways cache a label's target for 5
  seconds, so a move reaches every replica within that time with no extra database
  round trip per request. Versions are cached until the process exits, since they
  never change.

## Templates

```text
You triage support tickets for {{product}}. Reply in {{ language }}.
```

- **Placeholders.** A placeholder is `{{name}}`, with optional spaces inside the
  braces. A name is a letter or `_`, then up to 63 letters, digits or `_`. The
  template's variables are exactly the placeholders it uses.
- **No logic.** Substitution has no expressions, conditions, loops, filters or
  includes, so there is nothing to inject.
- **One pass.** Rendering is a single pass. A value containing `{{other}}` is inserted
  literally and never expanded, so user input passed as one variable cannot fill
  another.
- **Values.** They must be strings, numbers or booleans. Numbers and booleans are
  written as text (`3`, `1.5`, `true`).
- **Exact match.** The variables a request gives must match the template's exactly. A
  missing or unknown variable is a **400** that names them, never a silent blank.
- **Declared variables.** When saving, you may list the variables you expect. If the
  list does not match the placeholders (a typo, a forgotten variable), the save is
  refused.

## Using a prompt

**Rendered by the gateway.** Pass `prompt_ref` in the chat request:

```python
client.chat.completions.create(
    model="smart",
    messages=[],  # optional: extra turns, appended after the rendered prompt
    extra_body={
        "prompt_ref": {
            "name": "support-triage",
            "label": "production",  # or "version": 3; neither means production
            "variables": {"product": "Switchboard", "language": "English"},
        }
    },
)
```

The rendered messages come first, then any `messages` in the request. `prompt_ref` is
removed before routing, so the provider never sees it. Guardrails, the cache and routing
rules all see the rendered request.

| Error | Status | `code` |
|---|---|---|
| Unknown prompt, version or label | 404 | `prompt_not_found` |
| Missing or unknown variables | 400 | `invalid_prompt_variables` (the message lists them) |
| Both `version` and `label`, or unknown fields | 400 | `invalid_prompt_ref` |
| The registry's database is down | 503 | `prompts_unavailable` |

**Fetched by the client.** For clients that render the prompt themselves:

```bash
curl -H "Authorization: Bearer $KEY" "http://127.0.0.1:7080/v1/prompts/support-triage?label=staging"
```

```json
{"object": "prompt", "name": "support-triage", "version": 4, "label": "staging",
 "variables": ["language", "product"],
 "messages": [{"role": "system", "content": "You triage ... {{product}} ..."}]}
```

Any valid virtual key can read prompts. Prompts are shared across teams; the registry is
for prompts, not secrets.

## Managing prompts

**In the admin console.** The **Prompts** page lists prompts with their labels. A
prompt's page shows:

- its labels, with controls to move them or add new ones;
- requests, spend, median latency and 5xx rate per version over the last 30 days;
- a line diff between any two versions;
- every version, with its note, author and time;
- an editor for the next version, which shows the variables as you type.

**Through the admin API.** Session auth, CSRF defences, and every change audited
([ADMIN.md](ADMIN.md)):

| | |
|---|---|
| `GET /admin/api/prompts` | Every prompt with its latest version and labels. |
| `GET /admin/api/prompts/{name}` | Versions, labels, and usage per version. |
| `POST /admin/api/prompts/{name}/versions` | `{messages, variables?, note?, description?}`. Creates the prompt with its first version. |
| `PUT /admin/api/prompts/{name}/labels/{label}` | `{version}`. Returns the version it pointed at before. |
| `DELETE /admin/api/prompts/{name}/labels/{label}` | Remove a label. |

## Metrics

`switchboard_prompt_resolutions_total{result}`, where `result` is one of `rendered`,
`fetched`, `not_found`, `invalid_variables` or `unavailable`. It is on the gateway
internals dashboard.
