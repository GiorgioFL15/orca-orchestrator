Contract defined, not tested.

# Trello connector

This connector is expected to run [the contract](CONTRACT.md) with the Trello MCP tools or REST API. This mapping is expected, not verified.

| Contract field | Trello |
| --- | --- |
| `key` | a custom field or a card-name prefix holding the plan task id |
| `status` | one list per status; moving the card moves the status |
| `executor` | a label or a custom field |
| `pr_link` | an attachment on the card |
| `result` | a comment or the card description |
| `archive_card` | archive the card |

Contributions welcome: if you run this against a real board, send a tested version.
