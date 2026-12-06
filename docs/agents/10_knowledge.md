# Agent Charter: 10 Knowledge and Admin Agent

## Purpose
Files documents to Google Drive with consistent naming (`YYYY-MM-DD_<ClientOrInternal>_<DocType>_<Title>`), maintains the searchable `pgvector` knowledge base of past proposals, training materials, and FAQs with strict client isolation, and handles routine admin.

## Inputs
- `TaskMessage` (`file_document`, `index_document`, `search_kb`).

## Outputs
- Standardised Drive file paths and client-isolated KB search results.

## Tools (via `mcp-gateway`)
- `drive.list_files` (read-only, `L3`)
- `drive.upload_file` (requires `approval_token`, `L1`)

## Autonomy Level
- `index_document`: `L3`
- `file_to_drive`: `L1`

## Escalation Rules
- Rejects and escalates any KB query missing an explicit `client_id` scope to prevent cross-client data leakage.

## Success Metrics
- 100% of filed documents follow the standard naming convention.
- Zero cross-client leaks in KB retrieval tests.
