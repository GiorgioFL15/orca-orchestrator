Contract defined, not tested.

# Jira connector

This connector is expected to run [the contract](CONTRACT.md) with the Jira MCP tools or REST API. This mapping is expected, not verified.

| Contract field | Jira |
| --- | --- |
| `key` | a custom field or label holding the plan task id |
| `status` | issue status, changed through a workflow transition |
| `executor` | a custom field or a label |
| `pr_link` | a remote link on the issue |
| `result` | a comment or a custom text field |
| `archive_card` | a closed or archived status, or a label the operator names |

Contributions welcome: if you run this against a real project, send a tested version.
