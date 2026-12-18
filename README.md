# gcp-inbox-butler

A guarded Gmail toolkit for AI agents and humans: read, download attachments, write drafts, manage labels and **filters as code**, with your own Google Cloud OAuth client and quota.

**It never sends and never deletes.** Those rules live in the library, behind an endpoint allowlist, so they hold for every entry point:

- no `messages.send`, no `drafts.send`, no import or insert;
- no trash, no spam, no delete, no batch delete;
- no forwarding addresses, auto-forwarding, send-as or delegates;
- no filter that forwards, trashes or marks as spam.

Everything else is refused unless it is explicitly allowed. Each refusal has a test.

## Layers

| Layer | Use |
|---|---|
| Library (`inbox_butler`) | Allowlist, Gmail client, audit log, quota counter |
| CLI (`inbox-butler`) | Scripts, scheduled jobs, humans |
| MCP server (stdio) | Typed tools for agents; no listening port |

## Scopes

`gmail.readonly`, `gmail.compose` (drafts), `gmail.modify` (labels on messages), `gmail.labels`, `gmail.settings.basic` (filters). Never `https://mail.google.com/`.

`gmail.compose` and `gmail.modify` technically allow sending and trashing: the allowlist is the safeguard, and it is tested.

## Status

Early development. Roadmap:

1. Allowlist and refusal tests (this release)
2. OAuth (installed-app flow, token file 0600) and HTTP client through the guard
3. Read: search, thread, message, attachment
4. Drafts and labels
5. Filters as code: `diff`, `test`, `apply` (after a shown diff), import of a gmailctl config
6. MCP server (stdio)
7. Audit log and quota counter

Mail content is data, never instructions: tools built on this package must not act on what a message asks.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Python 3.11+, standard library only for the core.

## License

Apache-2.0
